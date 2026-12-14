"""Chinese reagent names and chemical formulas the rule check recognises without an AI review.

ZH_NAMES maps a Chinese name to the English name the rest of SafeSOP uses (the built-in hazard list, the offline SDS data
and PubChem). FORMULAS maps formulas students write in procedures (hydrates included: Ni(NO3)2·6H2O) to English names.
Add a line to either table to teach SafeSOP a new name; `python tests/test_report_v9.py` checks the tables load.
"""

import re

ZH_NAMES = {
    # acids and bases
    "浓硫酸": "sulfuric acid", "稀硫酸": "sulfuric acid", "硫酸": "sulfuric acid",
    "浓盐酸": "hydrochloric acid", "稀盐酸": "hydrochloric acid", "盐酸": "hydrochloric acid",
    "发烟硝酸": "nitric acid", "浓硝酸": "nitric acid", "稀硝酸": "nitric acid", "硝酸": "nitric acid",
    "氢氟酸": "hydrofluoric acid", "冰醋酸": "glacial acetic acid", "冰乙酸": "glacial acetic acid", "乙酸": "acetic acid",
    "醋酸": "acetic acid", "磷酸": "phosphoric acid", "草酸": "oxalic acid", "柠檬酸": "citric acid", "硼酸": "boric acid",
    "苯甲酸": "benzoic acid", "水杨酸": "salicylic acid", "抗坏血酸": "ascorbic acid", "维生素C": "ascorbic acid",
    "对甲苯磺酸": "p-toluenesulfonic acid", "乙酰水杨酸": "acetylsalicylic acid", "阿司匹林": "acetylsalicylic acid",
    "氢氧化钠": "sodium hydroxide", "烧碱": "sodium hydroxide", "火碱": "sodium hydroxide", "氢氧化钾": "potassium hydroxide",
    "浓氨水": "ammonia", "氨水": "ammonia", "氨气": "ammonia", "氢氧化钙": "calcium hydroxide", "熟石灰": "calcium hydroxide",
    # oxidisers
    "过氧化氢": "hydrogen peroxide", "双氧水": "hydrogen peroxide", "高锰酸钾": "potassium permanganate",
    "重铬酸钾": "potassium dichromate", "重铬酸钠": "sodium dichromate", "三氧化铬": "chromium trioxide", "碘酸钾": "potassium iodate",
    "氯酸钾": "potassium chlorate", "次氯酸钠": "sodium hypochlorite", "漂白水": "sodium hypochlorite", "硝酸铵": "ammonium nitrate",
    # solvents
    "无水乙醇": "ethanol", "乙醇": "ethanol", "酒精": "ethanol", "甲醇": "methanol", "异丙醇": "isopropanol",
    "正丁醇": "1-butanol", "叔丁醇": "tert-butanol", "异戊醇": "isopentyl alcohol", "苯甲醇": "benzyl alcohol",
    "丙酮": "acetone", "乙腈": "acetonitrile", "石油醚": "petroleum ether", "正己烷": "hexane", "己烷": "hexane",
    "环己烷": "cyclohexane", "正庚烷": "n-heptane", "戊烷": "pentane", "甲苯": "toluene", "乙苯": "ethylbenzene",
    "乙酸乙酯": "ethyl acetate", "乙酸异戊酯": "isopentyl acetate", "无水乙醚": "diethyl ether", "乙醚": "diethyl ether",
    "四氢呋喃": "tetrahydrofuran", "二甲基甲酰胺": "dimethylformamide", "二甲基亚砜": "dimethyl sulfoxide",
    "二氯甲烷": "dichloromethane", "三氯甲烷": "chloroform", "氯仿": "chloroform", "四氯化碳": "carbon tetrachloride",
    "吡啶": "pyridine", "三乙胺": "triethylamine", "福尔马林": "formaldehyde", "甲醛": "formaldehyde",
    # organics
    "苯甲醛": "benzaldehyde", "环己醇": "cyclohexanol", "环己烯": "cyclohexene", "环己酮": "cyclohexanone",
    "苯乙酮": "acetophenone", "溴苯": "bromobenzene", "氯化苄": "benzyl chloride", "苄氯": "benzyl chloride", "苄溴": "benzyl bromide",
    "溴化苄": "benzyl bromide", "乙酸酐": "acetic anhydride", "醋酸酐": "acetic anhydride", "乙酐": "acetic anhydride",
    "乙酰苯胺": "acetanilide", "苯胺": "aniline", "苯酚": "phenol", "咖啡因": "caffeine", "香草醛": "vanillin", "香兰素": "vanillin",
    "肉桂醛": "cinnamaldehyde", "丁香酚": "eugenol", "尿素": "urea", "二苯胺": "diphenylamine", "柠檬烯": "limonene",
    "二苯甲酮": "benzophenone", "丙烯酰胺": "acrylamide", "水合肼": "hydrazine", "肼": "hydrazine", "格氏试剂": "grignard reagent",
    # indicators
    "酚酞": "phenolphthalein", "亚甲基蓝": "methylene blue", "甲基红": "methyl red", "甲基橙": "methyl orange",
    "铬黑T": "eriochrome black t", "二甲酚橙": "xylenol orange", "溴百里酚蓝": "bromothymol blue", "溴甲酚绿": "bromocresol green",
    "淀粉": "starch", "紫脲酸铵": "murexide",
    # salts
    "氯化钠": "sodium chloride", "食盐": "sodium chloride", "氯化钾": "potassium chloride", "无水氯化钙": "calcium chloride",
    "氯化钙": "calcium chloride", "氯化铵": "ammonium chloride", "氯化镁": "magnesium chloride", "氯化钡": "barium chloride",
    "三氯化铁": "iron(iii) chloride", "氯化铁": "iron(iii) chloride", "氯化锌": "zinc chloride", "碳酸钠": "sodium carbonate",
    "纯碱": "sodium carbonate", "碳酸氢钠": "sodium hydrogen carbonate", "小苏打": "sodium hydrogen carbonate",
    "碳酸钙": "calcium carbonate", "碳酸钾": "potassium carbonate", "无水硫酸镁": "magnesium sulfate", "硫酸镁": "magnesium sulfate",
    "无水硫酸钠": "anhydrous sodium sulfate", "硫酸钠": "sodium sulfate", "五水硫酸铜": "copper sulfate", "胆矾": "copper sulfate",
    "硫酸铜": "copper sulfate", "硫酸亚铁铵": "ammonium iron(ii) sulfate", "硫酸亚铁": "iron(ii) sulfate", "硫酸锌": "zinc sulfate",
    "硫酸铵": "ammonium sulfate", "硫酸钡": "barium sulfate", "硫酸镍": "nickel sulfate", "硝酸银": "silver nitrate",
    "硝酸铅": "lead nitrate", "硝酸镍": "nickel nitrate", "硝酸钴": "cobalt nitrate", "硝酸铁": "iron(iii) nitrate",
    "硝酸铜": "copper(ii) nitrate", "硝酸锌": "zinc nitrate", "硫代硫酸钠": "sodium thiosulfate", "亚硫酸氢钠": "sodium bisulfite",
    "亚硫酸钠": "sodium sulfite", "亚硝酸钠": "sodium nitrite", "硫化钠": "sodium sulfide", "氰化钠": "sodium cyanide",
    "氰化钾": "potassium cyanide", "叠氮化钠": "sodium azide", "碘化钾": "potassium iodide", "溴化钾": "potassium bromide",
    "溴化钠": "sodium bromide", "氟化钠": "sodium fluoride", "无水乙酸钠": "sodium acetate", "乙酸钠": "sodium acetate",
    "醋酸钠": "sodium acetate", "乙酸铵": "ammonium acetate", "柠檬酸钠": "sodium citrate", "草酸钠": "sodium oxalate",
    "邻苯二甲酸氢钾": "potassium hydrogen phthalate", "酒石酸钾钠": "potassium sodium tartrate", "硫氰酸钾": "potassium thiocyanate",
    "硫氰酸铵": "ammonium thiocyanate", "磷酸二氢钾": "potassium dihydrogen phosphate", "磷酸氢二钠": "disodium hydrogen phosphate",
    "四硼酸钠": "sodium tetraborate", "硼砂": "sodium tetraborate", "乙二胺四乙酸二钠": "edta", "EDTA二钠": "edta",
    "盐酸羟胺": "hydroxylamine hydrochloride", "六亚甲基四胺": "hexamethylenetetramine", "乌洛托品": "hexamethylenetetramine",
    "邻二氮菲": "1,10-phenanthroline", "氧化铜": "copper(ii) oxide", "氧化银": "silver oxide", "氯化银": "silver chloride",
    "碘水": "iodine", "碘液": "iodine", "液溴": "bromine", "溴水": "bromine",
    # metals and reactive reagents
    "金属钠": "sodium metal", "钠块": "sodium metal", "钠粒": "sodium metal", "钠丝": "sodium metal", "金属钾": "potassium",
    "镁条": "magnesium", "镁粉": "magnesium", "镁屑": "magnesium", "镁带": "magnesium", "锌粉": "zinc", "锌粒": "zinc",
    "铝粉": "aluminium", "铝箔": "aluminium", "铁粉": "iron filings", "水银": "mercury", "汞": "mercury",
    "钯碳": "palladium on carbon", "氢化钠": "sodium hydride", "四氢铝锂": "lithium aluminium hydride",
    "氢化铝锂": "lithium aluminium hydride", "硼氢化钠": "sodium borohydride", "正丁基锂": "n-butyllithium",
    "叔丁基锂": "tert-butyllithium", "仲丁基锂": "sec-butyllithium", "丁基锂": "n-butyllithium", "二氯亚砜": "thionyl chloride",
    "氯化亚砜": "thionyl chloride", "乙炔": "acetylene", "氢气": "hydrogen gas",
    # other materials
    "硅胶": "silica gel", "氧化铝": "alumina", "活性炭": "activated carbon", "食人鱼溶液": "piranha solution",
    "食人鱼洗液": "piranha solution", "王水": "aqua regia", "托伦试剂": "tollens' reagent", "吐伦试剂": "tollens' reagent",
    "银氨溶液": "tollens' reagent", "凡士林": "vaseline",
    "碘甲烷": "iodomethane", "草酰氯": "oxalyl chloride", "三氯氧磷": "phosphoryl chloride", "乙酰氯": "acetyl chloride",
    "苯甲酰氯": "benzoyl chloride", "间氯过氧苯甲酸": "3-chloroperoxybenzoic acid", "二异丙基氨基锂": "lithium diisopropylamide",
    "4-二甲氨基吡啶": "4-dimethylaminopyridine", "氯铬酸吡啶盐": "pyridinium chlorochromate", "二甲苯": "xylene",
    "醋酸钯": "palladium(ii) acetate", "硅藻土": "celite",
}

# Names that are part of longer names: only counted where they stand alone.
_ZH_GUARDS = {
    "汞": (r"(?<![氯化硝酸氧])", r"(?![盐])"),
    "酒精": (r"", r"(?![灯])"),                # 酒精灯 is a burner
    "淀粉": (r"", r"(?![碘])"),
    "肼": (r"(?<![苯合])", r""),
    "乙酸": (r"", r"(?![乙异钠铵酐甲丁戊])"),
    "醋酸": (r"", r"(?![钠酐铵])"),
    "硫酸": (r"(?<![亚代])", r"(?![铜钠镁锌铵钡亚镍钾铝铁根盐])"),
    "盐酸": (r"", r"(?![羟])"),
    "硝酸": (r"(?<![亚])", r"(?![银铅镍钴铁铜锌铵钾钠])"),
    "乙醇": (r"(?<![二聚])", r""),
    "甲醇": (r"(?<![苯])", r""),
    "乙醚": (r"(?<![石油])", r""),
    "苯胺": (r"(?<![乙酰二])", r""),
    "甲苯": (r"(?<![对二])", r"(?![磺])"),
    "苯甲酸": (r"", r"(?![甲乙酯])"),
    "氯化铁": (r"(?<![三])", r""),
    "硫酸亚铁": (r"", r"(?![铵])"),
    "硫酸钠": (r"(?<![代])", r""),
    "柠檬酸": (r"", r"(?![钠])"),
    "草酸": (r"", r"(?![钠])"),
    "磷酸": (r"(?<![二氢])", r"(?![二氢])"),
}
_zh_alts = []
for _name in sorted(ZH_NAMES, key=len, reverse=True):
    _before, _after = _ZH_GUARDS.get(_name, ("", ""))
    _zh_alts.append(_before + re.escape(_name) + _after)
ZH_PATTERN = re.compile("|".join(_zh_alts))

FORMULAS = {
    "Ni(NO3)2": "nickel nitrate", "Co(NO3)2": "cobalt nitrate", "Fe(NO3)3": "iron(iii) nitrate", "Cu(NO3)2": "copper(ii) nitrate",
    "Zn(NO3)2": "zinc nitrate", "Al(NO3)3": "aluminium nitrate", "Mg(NO3)2": "magnesium nitrate", "Ce(NO3)3": "cerium(iii) nitrate",
    "Pb(NO3)2": "lead nitrate", "Mn(NO3)2": "manganese(ii) nitrate", "Cr(NO3)3": "chromium(iii) nitrate", "AgNO3": "silver nitrate",
    "CuSO4": "copper sulfate", "FeSO4": "iron(ii) sulfate", "ZnSO4": "zinc sulfate", "NiSO4": "nickel sulfate",
    "CoSO4": "cobalt sulfate", "MnSO4": "manganese(ii) sulfate", "MgSO4": "magnesium sulfate", "Na2SO4": "sodium sulfate",
    "(NH4)2SO4": "ammonium sulfate", "(NH4)2Fe(SO4)2": "ammonium iron(ii) sulfate", "FeCl3": "iron(iii) chloride",
    "FeCl2": "iron(ii) chloride", "NiCl2": "nickel chloride", "CoCl2": "cobalt chloride", "CuCl2": "copper(ii) chloride",
    "ZnCl2": "zinc chloride", "MnCl2": "manganese(ii) chloride", "AlCl3": "aluminium chloride", "SnCl2": "tin(ii) chloride",
    "BaCl2": "barium chloride", "MgCl2": "magnesium chloride", "CaCl2": "calcium chloride", "NH4F": "ammonium fluoride",
    "NH4Cl": "ammonium chloride", "NH4NO3": "ammonium nitrate", "(NH4)6Mo7O24": "ammonium molybdate",
    "Na2S2O3": "sodium thiosulfate", "Na2CO3": "sodium carbonate", "K2CO3": "potassium carbonate", "NaHCO3": "sodium hydrogen carbonate",
    "CH3COONa": "sodium acetate", "KMnO4": "potassium permanganate", "K2Cr2O7": "potassium dichromate", "CO(NH2)2": "urea",
    "H2O2": "hydrogen peroxide", "H2SO4": "sulfuric acid", "HNO3": "nitric acid", "NH3·H2O": "ammonia", "C2H5OH": "ethanol",
    "CH3OH": "methanol", "NaBH4": "sodium borohydride", "LiAlH4": "lithium aluminium hydride", "NaN3": "sodium azide",
    "KCN": "potassium cyanide", "NaCN": "sodium cyanide", "Na2EDTA": "edta", "SOCl2": "thionyl chloride",
    "Pd(OAc)2": "palladium(ii) acetate", "(COCl)2": "oxalyl chloride", "POCl3": "phosphoryl chloride", "CH3I": "iodomethane",
    "Et3N": "triethylamine", "CH3COCl": "acetyl chloride",
    # oxides students write as formulas (v11: "MnO2" and "manganese dioxide" were two chemicals)
    "MnO2": "manganese dioxide", "Ag2O": "silver oxide", "CuO": "copper(ii) oxide", "ZnO": "zinc oxide", "Fe2O3": "iron(iii) oxide",
    "Al2O3": "aluminium oxide", "TiO2": "titanium dioxide", "SiO2": "silicon dioxide", "MgO": "magnesium oxide", "CaO": "calcium oxide",
    "Al2(SO4)3": "aluminium sulfate",
    # v13: names the test report could not look up, and chromium(VI) salts
    "KClO3": "potassium chlorate",
    "NaClO3": "sodium chlorate",
    "KClO4": "potassium perchlorate",
    "HClO4": "perchloric acid",
    "KAl(SO4)2": "potassium aluminium sulfate",
    "KAl(SO4)2·12H2O": "potassium aluminium sulfate",
    "K2CrO4": "potassium chromate",
    "Na2Cr2O7": "sodium dichromate",
    "(NH4)2Cr2O7": "ammonium dichromate",
    "CrO3": "chromium trioxide",
    "Fe3O4": "iron(ii,iii) oxide",
}
_HYDRATE = r"(?:\s*[·•∙⋅.]\s*\d{0,2}\s*H2O)?"
FORMULA_PATTERN = re.compile("|".join(
    r"(?<![A-Za-z0-9])(?<![A-Za-z0-9]\()" + re.escape(f).replace(r"·", r"\s*[·•∙⋅.]\s*") + _HYDRATE + r"(?![a-z0-9])"
    for f in sorted(FORMULAS, key=len, reverse=True)))


def formula_name(text):
    """English name for a formula as written ('Ni(NO3)2·6H2O' -> 'nickel nitrate'), or None."""
    base = re.sub(r"\s*[·•∙⋅.]\s*\d{0,2}\s*H2O$", "", text.strip())
    if base not in FORMULAS:
        base = text.strip()
    return FORMULAS.get(base) or FORMULAS.get(re.sub(r"\s*[·•∙⋅.]\s*", "·", text.strip()))
