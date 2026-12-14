"""SafeSOP Auditor: upload a lab SOP and get a safety review and a safer SOP back."""

import argparse
import os
from pathlib import Path

# The base model ships in base_model/: never ask Hugging Face for anything (no 429 rate limits, no waiting at start-up)
if (Path(__file__).resolve().parent / "base_model" / "config.json").is_file():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import torch
from safetensors.torch import load_model
from transformers import AutoModel, AutoTokenizer

from safesop_web import make_app
from train_safesop_ner import BASE, LOCAL_BASE, TAGS, base_source, encode, extract_spans


ROOT = Path(__file__).resolve().parent


def load_ner(weights, base_model=BASE):
    """Load the trained NER head and return ner(text) -> [(start, end, label), ...]."""
    if not weights.is_file():
        raise FileNotFoundError(f"Find your trained weight file at {weights}")

    torch.set_num_threads(min(6, os.cpu_count() or 1))
    device = torch.device("cpu")
    source, options = base_source(base_model)
    try:
        tokenizer = AutoTokenizer.from_pretrained(source, use_fast=True, **options)
        encoder = AutoModel.from_pretrained(source, use_safetensors=True, **options).eval()
    except OSError as e:
        if source == str(LOCAL_BASE):
            raise OSError(f"The base_model folder is incomplete or damaged ({e}). Unzip the SafeSOP package again. "
                          "base_model 文件夹不完整，请重新解压 SafeSOP 压缩包。") from e
        raise OSError(f"{e}\nThe base_model folder is missing, so SafeSOP tried to download the base model. "
                      "Unzip the full SafeSOP package, with the base_model folder next to app.py. "
                      "缺少 base_model 文件夹：请把完整的 SafeSOP 压缩包重新解压，base_model 要和 app.py 在同一层。") from e
    head = torch.nn.Linear(encoder.config.hidden_size, len(TAGS))
    load_model(head, str(weights), device="cpu")
    head.eval()

    def ner(text):
        if not text.strip():
            return []
        with torch.no_grad():
            documents, features = encode([{"text": text}], tokenizer, encoder, device)
            tag_ids = head(features[0]).argmax(dim=-1).tolist()
        return sorted(extract_spans(tag_ids, documents[0][1]))

    return ner


def create_app(weights, base_model=BASE):
    return make_app(load_ner(weights, base_model))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, default=(
        ROOT / "safesop_ner" / "safesop_ner_head.safetensors"
    ))
    parser.add_argument("--base-model", default=BASE)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not args.weights.is_file():
        parser.error(f"Model weights not found: {args.weights}")
    print("Loading the SafeSOP model…", flush=True)
    app = create_app(args.weights, args.base_model)
    if os.environ.get("ANTHROPIC_API_KEY"):
        print("AI review: Claude", flush=True)
    elif os.environ.get("GEMINI_API_KEY"):
        print("AI review: Gemini", flush=True)
    elif os.environ.get("SAFESOP_LLM_URL"):
        print(f"AI review: {os.environ['SAFESOP_LLM_URL']}", flush=True)
    else:
        print("No API key set: audits use the rule-based check only (set GEMINI_API_KEY for a free AI review).", flush=True)
    print(f"Open http://127.0.0.1:{args.port}", flush=True)
    app.run(host="127.0.0.1", port=args.port, threaded=False)


if __name__ == "__main__":
    main()
