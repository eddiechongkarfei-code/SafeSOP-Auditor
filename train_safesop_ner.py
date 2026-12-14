"""Train and run a SafeSOP NER head on frozen DistilBERT embeddings."""

import argparse
from bisect import bisect_left, bisect_right
from copy import deepcopy
import json
import os
from pathlib import Path

import torch
from safetensors.torch import load_model, save_model
from transformers import AutoModel, AutoTokenizer


BASE = "distilbert/distilbert-base-cased"
REVISION = "6ea81172465e8b0ad3fddeed32b986cdcdcffcf0"
# A copy of BASE at REVISION shipped with the app, so it starts without internet.
LOCAL_BASE = Path(__file__).resolve().parent / "base_model"


def base_source(base_model=BASE):
    """Where to load the base model from: the shipped base_model folder when it is there, else the Hugging Face Hub."""
    if base_model == BASE and (LOCAL_BASE / "config.json").is_file():
        return str(LOCAL_BASE), {"local_files_only": True}
    return base_model, ({"revision": REVISION} if base_model == BASE else {})
CLASSES = ("Material", "Operation", "Synthesis-Apparatus")
TAGS = ["O"] + [f"{prefix}-{kind}" for kind in CLASSES for prefix in ("B", "I")]
TAG_ID = {tag: index for index, tag in enumerate(TAGS)}
WINDOW = 254


def read_split(directory, split):
    with (directory / f"{split}.jsonl").open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def tokenize(record, tokenizer):
    encoded = tokenizer(
        record["text"], add_special_tokens=False, truncation=False,
        return_offsets_mapping=True, verbose=False,
    )
    offsets = encoded["offset_mapping"]
    starts = [start for start, _ in offsets]
    ends = [end for _, end in offsets]
    tags = torch.zeros(len(offsets), dtype=torch.long)
    gold = set()
    unaligned = 0
    for entity in record.get("entities", []):
        start, end, kind = entity["start"], entity["end"], entity["label"]
        gold.add((start, end, kind))
        first = bisect_right(ends, start)
        after = bisect_left(starts, end)
        if first >= after or starts[first] != start or ends[after - 1] != end:
            tags[first:after] = -100
            unaligned += 1
            continue
        tags[first] = TAG_ID[f"B-{kind}"]
        tags[first + 1:after] = TAG_ID[f"I-{kind}"]
    return encoded["input_ids"], offsets, tags, gold, unaligned


@torch.no_grad()
def encode(records, tokenizer, encoder, device):
    docs = [tokenize(record, tokenizer) for record in records]
    windows = []
    for doc_index, (ids, _, _, _, _) in enumerate(docs):
        for start in range(0, len(ids), WINDOW):
            windows.append((doc_index, start, ids[start:start + WINDOW]))

    features = [
        torch.empty((len(ids), encoder.config.hidden_size)) for ids, *_ in docs
    ]
    windows.sort(key=lambda window: len(window[2]))
    for start in range(0, len(windows), 8):
        batch = windows[start:start + 8]
        inputs = [[tokenizer.cls_token_id, *ids, tokenizer.sep_token_id]
                  for _, _, ids in batch]
        padded = tokenizer.pad({"input_ids": inputs}, return_tensors="pt")
        hidden = encoder(**{key: value.to(device) for key, value in padded.items()})
        states = hidden.last_hidden_state.cpu()
        for index, (doc_index, position, ids) in enumerate(batch):
            features[doc_index][position:position + len(ids)] = states[index, 1:1 + len(ids)]
        if (start // 8 + 1) % 20 == 0:
            print(f"  Encoded {start + len(batch)}/{len(windows)} windows", flush=True)
    return docs, features


def extract_spans(ids, offsets):
    spans = set()
    active = None
    for tag_id, (start, end) in zip(ids, offsets):
        prefix, _, kind = TAGS[tag_id].partition("-")
        if prefix == "I" and active and active[2] == kind:
            active = (active[0], end, kind)
            continue
        if active:
            spans.add(active)
        active = (start, end, kind) if prefix != "O" else None
    if active:
        spans.add(active)
    return spans


def score(correct, predicted, expected):
    precision = correct / predicted if predicted else 0
    recall = correct / expected if expected else 0
    f1 = 2 * correct / (predicted + expected) if predicted + expected else 0
    return dict(precision=precision, recall=recall, f1=f1, support=expected)


@torch.no_grad()
def evaluate(head, docs, features, device):
    scores = {kind: [0, 0, 0] for kind in CLASSES}
    for (_, offsets, _, gold, _), feature in zip(docs, features):
        predictions = head(feature.to(device)).argmax(dim=-1).tolist()
        spans = extract_spans(predictions, offsets)
        for kind, counts in scores.items():
            counts[0] += sum(span[2] == kind for span in spans & gold)
            counts[1] += sum(span[2] == kind for span in spans)
            counts[2] += sum(span[2] == kind for span in gold)
    overall = score(*map(sum, zip(*scores.values())))
    return {
        "overall": overall,
        "by_label": {kind: score(*counts) for kind, counts in scores.items()},
        "unaligned_gold_spans": sum(document[-1] for document in docs),
        "documents": len(docs),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("prepared"))
    parser.add_argument("--output", type=Path, default=Path("safesop_ner"))
    parser.add_argument("--base-model", default=BASE)
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--predict", help="Tag an English sentence using the saved head")
    args = parser.parse_args()
    if args.epochs < 1:
        parser.error("--epochs must be at least 1")

    torch.manual_seed(42)
    torch.set_num_threads(min(6, os.cpu_count() or 1))
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    source, model_args = base_source(args.base_model)
    tokenizer = AutoTokenizer.from_pretrained(source, use_fast=True, **model_args)
    encoder = AutoModel.from_pretrained(
        source, use_safetensors=True, **model_args
    ).eval().to(device)
    encoder.requires_grad_(False)
    head = torch.nn.Linear(encoder.config.hidden_size, len(TAGS)).to(device)
    weights = args.output / "safesop_ner_head.safetensors"

    if args.predict is not None:
        load_model(head, str(weights), device=str(device))
        docs, features = encode([{"text": args.predict}], tokenizer, encoder, device)
        with torch.no_grad():
            tags = head(features[0].to(device)).argmax(dim=-1).tolist()
        spans = sorted(extract_spans(tags, docs[0][1]))
        for start, end, kind in spans:
            print(f"{args.predict[start:end]} -> {kind}")
        if not spans:
            print("No entities predicted.")
        return

    print(f"Encoding train on {device}", flush=True)
    train_docs, train_features = encode(read_split(args.data, "train"), tokenizer, encoder, device)
    print("Encoding validation", flush=True)
    dev_docs, dev_features = encode(read_split(args.data, "dev"), tokenizer, encoder, device)
    targets = torch.cat([doc[2] for doc in train_docs])
    inputs = torch.cat(train_features)
    supervised = targets >= 0
    inputs, targets = inputs[supervised], targets[supervised]
    counts = torch.bincount(targets, minlength=len(TAGS)).clamp_min(1)
    class_weights = (counts.max() / counts.float()).pow(0.35).to(device)
    criterion = torch.nn.CrossEntropyLoss(weight=class_weights)
    optimizer = torch.optim.AdamW(head.parameters(), lr=0.003)
    best_f1 = -1
    best_epoch = 0
    args.output.mkdir(parents=True, exist_ok=True)

    for epoch in range(1, args.epochs + 1):
        for batch in torch.randperm(len(targets)).split(512):
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(head(inputs[batch].to(device)), targets[batch].to(device))
            loss.backward()
            optimizer.step()
        metrics = evaluate(head, dev_docs, dev_features, device)
        f1 = metrics["overall"]["f1"]
        print(f"Epoch {epoch:2}: validation F1 = {f1:.4f}", flush=True)
        if f1 > best_f1:
            best_f1, best_epoch = f1, epoch
            best_state = deepcopy(head.state_dict())
            best_metrics = metrics

    head.load_state_dict(best_state)
    save_model(head, str(weights))
    print("Encoding held-out test", flush=True)
    test_docs, test_features = encode(read_split(args.data, "test"), tokenizer, encoder, device)
    test_metrics = evaluate(head, test_docs, test_features, device)
    report = {
        "base_model": BASE,
        "base_revision": REVISION,
        "method": "Frozen DistilBERT encoder and trained token-classification head",
        "scoring": "Exact character span and label, micro-averaged",
        "epochs": args.epochs,
        "best_validation_epoch": best_epoch,
        "train_documents": len(train_docs),
        "train_unaligned_gold_spans": sum(document[-1] for document in train_docs),
        "validation": best_metrics,
        "test": test_metrics,
    }
    (args.output / "safesop_ner_metrics.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Best validation epoch: {best_epoch}")
    print(f"Held-out test F1: {test_metrics['overall']['f1']:.4f}")
    print(f"Saved weights and metrics in {args.output.resolve()}")


if __name__ == "__main__":
    main()
