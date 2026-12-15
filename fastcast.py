# -*- coding: utf-8 -*-
"""装備のファストキャスト (%) を、Windower の res から足し合わせる (ナイトの 3 段階の着替えの計算に使う)。

日英の説明を照合し、本体に有効な確定分とオーグメントを集計する。
"""
import os
import re
import unicodedata

from i18n import L

_ITEM = re.compile(r'^\s*\[(\d+)\]\s*=\s*\{id=\d+,en="((?:[^"\\]|\\.)*)",ja="((?:[^"\\]|\\.)*)"')
_DESC = re.compile(r'^\s*\[(\d+)\]\s*=\s*\{id=\d+,en="((?:[^"\\]|\\.)*)"')
_FC = re.compile(r'(?:fast\s*cast|ファストキャスト)"?\s*([+-]\s*\d+)?\s*(%?)', re.I)
_OTHER = re.compile(r'(?:automaton|pet|avatar|wyvern|trust|sphere|オートマトン|ペット|召喚獣|飛竜|フェイス|発動スフィア)\s*:$', re.I)
_EAR = re.compile(r'(right ear|left ear|右耳|左耳)\s*:$', re.I)


def _bonus(text, slot, augment=False):
    # 対象や条件はFCより前だけを見る。改行をまたぐ効果と、後続のペット性能を区別する。
    text = unicodedata.normalize("NFKC", text).replace(r'\"', '"').replace(r'\n', ' ').lower()
    total, unknown = 0, False
    for match in _FC.finditer(text):
        before = re.sub(r'\b(?:def|dmg|delay):\s*\d+', '', text[:match.start()])
        prefix = before[:before.rfind(':') + 1]
        if _OTHER.search(prefix):
            continue
        ear = _EAR.search(prefix)
        if ear:
            if slot not in ("right_ear", "left_ear"):
                unknown = True
                continue
            if (ear[1] in ("right ear", "右耳")) != (slot == "right_ear"):
                continue
        elif prefix:
            unknown = True
            continue
        tail = text[match.end():].lstrip()
        if not match[1] or re.match(r'[~〜–−-]\s*\d|\.\d', tail):
            unknown = True
        elif augment and (before.strip(' "') or tail):
            unknown = True
        elif not augment and not match[2] and tail and not tail.startswith('"'):
            unknown = True
        else:
            total += int(re.sub(r'\s+', '', match[1]))
    return total, unknown


# 説明に数値の無い装備の値 (Increases "Fast Cast" effect など)。
# オルンミラトルク = +5%: 作者のナイトの FC セット (sets.precast.FC.value = 69) の合計と、ほかの装備の値 64% の差で確認 (2026-10-26)
KNOWN_VAGUE = {"オルンミラトルク": 5, "orunmila's torque": 5}

# https://wiki.ffo.jp/html/2367.html （リキャスト短縮からの推定値）
_EARRING = {"ロケイシャスピアス", "loquac. earring", "loquacious earring"}
# https://wiki.ffo.jp/html/33912.html に記載された強化段階のみ。素の性能にFCはない。
_CAPE_RANKS = {1: 1, 5: 5, 6: 5, 15: 10}
_CAPE_FC = re.compile(r'(?:"fast cast"|fast cast|ファストキャスト|fc)\s*\+\s*(\d{1,2})\s*%?')
_CAPE_RANK = re.compile(r'(?:rank|ランク)\s*:?\s*(\d{1,2})(?:/rp:\d+)?')


def _normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).lower().split())


def _cape_fc(spec):
    # 装備照合用の文字列には書き戻さない。明示値とRankは同じ強化なので合算しない。
    values = set()
    for text in [*spec.get("augments", []), spec.get("augment", "")]:
        text = _normalized(text)
        explicit = _CAPE_FC.fullmatch(text)
        rank = _CAPE_RANK.fullmatch(text)
        if explicit:
            values.add(int(explicit[1]))
        elif rank and int(rank[1]) in _CAPE_RANKS:
            values.add(_CAPE_RANKS[int(rank[1])])
    if len(values) == 1:
        value = values.pop()
        if 1 <= value <= 10:
            return value, False
    return 0, True


_cache = {}


def _read(path):
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    if not text.strip():
        raise ValueError(L("空の装備データ: ", "Empty item data: ") + path)
    return text


def _tables(res_dir):
    """(名前 → [番号], 番号 → 説明のファストキャスト)。res_dir ごとに 1 回だけ読む。"""
    if res_dir in _cache:
        return _cache[res_dir]
    ids = {}
    for line in _read(os.path.join(res_dir, "items.lua")).splitlines():
        m = _ITEM.match(line)
        if m:
            for nm in (m.group(3), m.group(2).lower()):
                ids.setdefault(nm, []).append(int(m.group(1)))
    fc, described = {}, set()
    for line in _read(os.path.join(res_dir, "item_descriptions.lua")).splitlines():
        m = _ITEM.match(line) or _DESC.match(line)
        if m:
            number = int(m[1])
            described.add(number)
            texts = m.groups()[1:]
            if any(_FC.search(t) for t in texts):
                fc[number] = texts
    if not ids or not fc:
        raise ValueError(L("装備名またはFC説明を読み取れません: ", "Cannot parse item names or Fast Cast descriptions: ") + str(res_dir))
    _cache[res_dir] = (ids, fc, described)
    return _cache[res_dir]


def item_fast_cast(res_dir, item, slot=None):
    # 装備の割り当て先を優先。両言語または同名装備で値が異なる場合は自動確定しない。
    slot = slot or item.slot
    key = _normalized(item.name)
    if key.replace(" ", "") in ("フィフォレケープ+1", "fifolletcape+1"):
        return _cape_fc(item.spec)
    total, vague = 0, False
    if key not in _EARRING:
        for text in [*item.spec.get("augments", []), item.spec.get("augment", "")]:
            value, unknown = _bonus(text, slot, augment=True)
            total += value
            vague |= unknown
    if not res_dir:
        return (2, False) if key in _EARRING else (total, vague)
    ids, fc, described = _tables(res_dir)
    name = "ロケイシャスピアス" if key in _EARRING else item.name.strip()
    found = ids.get(name) or ids.get(name.lower()) or []
    if not found or any(i not in described for i in found):
        return total, True
    values = {_bonus(text, slot) for i in found for text in fc.get(i, ("",))}
    if len(values) != 1:
        return total, True
    value, unknown = values.pop()
    known = 2 if key in _EARRING else KNOWN_VAGUE.get(name.lower())
    if known is not None and not value:
        value, unknown = known, False
    return total + value, vague or unknown


FC_CAP = 80          # ファストキャストの上限 (装備と特性を合わせて)
MAIN_RDM_FC = 38     # 赤魔道士 (メイン) の特性 + ジョブポイント (作者の PLD.lua と同じ値)


def advice(total, job):
    """ファストキャストの合計 (装備) から、上限を超えて無駄になっていないかの知らせ。問題が無ければ空。"""
    if total <= 0:
        return ""
    if job == "RDM":
        whole = total + MAIN_RDM_FC
        if whole > FC_CAP:
            return L("赤魔道士の特性 %d%% を足すと %d%% で、上限 %d%% を %d%% 超えています。超えた分は無駄なので、"
                     "その部位をほかの性能の装備に替えられます。" % (MAIN_RDM_FC, whole, FC_CAP, whole - FC_CAP),
                     "With Red Mage's own %d%% Fast Cast trait you're at %d%%, %d%% over the %d%% cap. "
                     "That extra is wasted, so those slots could go to other stats." % (MAIN_RDM_FC, whole, whole - FC_CAP, FC_CAP))
        return ""
    if total > FC_CAP:
        return L("装備だけで上限 %d%% を %d%% 超えています。超えた分は無駄なので、その部位をほかの性能の装備に替えられます。"
                 % (FC_CAP, total - FC_CAP),
                 "Your gear alone is %d%% over the %d%% cap. That extra is wasted, so those slots could go to other stats."
                 % (total - FC_CAP, FC_CAP))
    if total + 20 > FC_CAP:
        return L("サポ赤にすると、サポートジョブのレベルによって上限80%%を超える場合があります。"
                 "Lv15～34は%d%%、Lv35～54は%d%%、Lv55以上は%d%%です。",
                 "With /RDM you may exceed the 80%% cap. Totals at subjob levels 15-34, 35-54 and 55+ are %d%%, %d%% and %d%%.") % (
                     total + 10, total + 15, total + 20)
    return ""


def set_fast_cast(res_dir, items):
    """セット ({部位: Item}) のファストキャストの合計 (%)。
    戻り値: (合計, [(部位, 名前, 値)] 値が 0 以外のもの, [名前] 数値の分からないファストキャストの装備)。"""
    rows, unknown = [], []
    for slot, it in (items or {}).items():
        v, vague = item_fast_cast(res_dir, it, slot)
        if v:
            rows.append((slot, it.name, v))
        if vague:
            unknown.append(it.name)
    return sum(v for _s, _n, v in rows), rows, unknown
