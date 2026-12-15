# -*- coding: utf-8 -*-
"""GearSwap の export (//gs export) の Lua を読む。

2 種類の形式を読める:
  1. 装備中のセット   : sets.exported = { main="…", head={ name="…", augments={…} }, … }  (スロットごとに 1 つ)
  2. 所持品の一覧     : 同じスロット名の行が重複して並ぶ ("item=" の行も混ざる)

Lua を実行せずに読む (他人から受け取ったファイルでも安全)。装備の表 { … } は、決まった項目 (name・augments・augment・bag・
priority) と、その型 (文字列・数) だけを受け付け、Lua 5.1 の書き方で作り直す。関数の呼び出し・変数・連結などの式を含む表は読まず、
理由を返す (生成する Lua に、装備データ以外の式を入れないため)。
"""
import math
import re

from i18n import L

SLOTS = ['main', 'sub', 'range', 'ammo', 'head', 'neck', 'left_ear', 'right_ear', 'body',
         'hands', 'left_ring', 'right_ring', 'back', 'waist', 'legs', 'feet']

# GearSwap が受け付けるスロットの別名 (GearSwap/statics.lua の slot_map)。//gs export 自身は正規名しか書かないが、
# 手で直したセットや他人のセットには混ざる
SLOT_ALIASES = {
    'ranged': 'range',
    'ear1': 'left_ear', 'ear2': 'right_ear', 'lear': 'left_ear', 'rear': 'right_ear',
    'learring': 'left_ear', 'rearring': 'right_ear',
    'ring1': 'left_ring', 'ring2': 'right_ring', 'lring': 'left_ring', 'rring': 'right_ring',
}

SLOT_JA = {
    'main': 'メイン', 'sub': 'サブ', 'range': '遠隔', 'ammo': '矢弾', 'head': '頭', 'neck': '首',
    'left_ear': '左耳', 'right_ear': '右耳', 'body': '胴', 'hands': '手', 'left_ring': '左指',
    'right_ring': '右指', 'back': '背', 'waist': '腰', 'legs': '脚', 'feet': '足',
}

_KEY = re.compile(r'([A-Za-z_][A-Za-z_0-9]*)\s*=\s*')
# 表 { … } の中で、改行のあとにスロット名= が出てくる = 閉じ括弧を忘れて、次の行の装備まで読んだ
_SLOT_NAMES = '|'.join(sorted(SLOTS + list(SLOT_ALIASES), key=len, reverse=True))
_SLOT_IN_TABLE = re.compile(r'\n\s*(?:%s)\s*=' % _SLOT_NAMES)
_ITEM_TABLE = re.compile(r'\{\s*name\s*=')      # 装備 1 つの表 { name="…", augments={…} }
_NO_EQUALS = re.compile(r'(?:^|[{,])[ \t]*(%s)[ \t]*["\'{]' % _SLOT_NAMES, re.M)


class UnsafeValue(ValueError):
    """装備の値に、許可していない式・項目・文字がある。メッセージは画面に出す理由。"""


# GearSwap が装備の表で読む項目 (GearSwap/equip_processing.lua の unpack_equip_list: name・priority・augments・augment・bag)
ITEM_FIELDS = ("name", "augments", "augment", "bag", "priority")
_LUA_ESCAPES = {'a': '\a', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t', 'v': '\v',
                '\\': '\\', '"': '"', "'": "'", '\n': '\n'}
_IDENT = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
_NUMBER = re.compile(r'-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')
_MAX_DEPTH = 2          # 装備の表 { … } と、その中の augments={ … } まで


def _has_control(s):
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in s)


def decode_string(text, i):
    """text[i] が引用符のとき、Lua 5.1 の文字列として読み、(中身, 次の位置) を返す。
    \\n・\\"・\\ddd などのエスケープは Lua と同じに読む。閉じていなければ ValueError。"""
    quote = text[i]
    j = i + 1
    n = len(text)
    out = []
    while j < n:
        c = text[j]
        if c == '\\' and j + 1 < n:
            d = text[j + 1]
            if '0' <= d <= '9':
                m = re.match(r'[0-9]{1,3}', text[j + 1:j + 4])
                v = int(m.group())
                if v > 127:
                    raise UnsafeValue(L("数字で書いた文字 (\\%s) は読めません" % m.group(),
                                        "Numeric escapes (\\%s) can't be read" % m.group()))
                out.append(chr(v))
                j += 1 + len(m.group())
                continue
            out.append(_LUA_ESCAPES.get(d, d))     # Lua 5.1 は、知らないエスケープを、その文字にする
            j += 2
            continue
        if c == quote:
            return ''.join(out), j + 1
        if c in '\r\n':
            break                       # Lua の "…" は行をまたげない (閉じ忘れ)
        out.append(c)
        j += 1
    raise ValueError('文字列が閉じていません')


def lua_quote(s, quote='"'):
    """Lua 5.1 の文字列の書き方にする (\\ と引用符をエスケープし、制御文字は \\ddd にする)。"""
    out = []
    for ch in s:
        if ch == '\\':
            out.append('\\\\')
        elif ch == quote:
            out.append('\\' + quote)
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append('\\%03d' % ord(ch))
        else:
            out.append(ch)
    return quote + ''.join(out) + quote


class _Table:
    """読んだ Lua の表。fields = {名前: 値}・items = [名前の無い値]。"""

    def __init__(self):
        self.fields = {}
        self.items = []


def _skip_ws(text, i):
    n = len(text)
    while i < n and text[i] in ' \t\r\n':
        i += 1
    return i


def _snippet(text, i):
    return text[i:i + 20].split('\n')[0]


def _parse_value(text, i, depth):
    """文字列・数・真偽値・表 (リテラルだけ) を読む。(値, 次の位置)。それ以外 (変数・関数の呼び出し・演算) は UnsafeValue。"""
    n = len(text)
    if i >= n:
        raise ValueError('値がありません')
    c = text[i]
    if c in ('"', "'"):
        return decode_string(text, i)
    if c == '{':
        return _parse_table(text, i, depth + 1)
    if c.isdigit() or c in '-.':
        m = _NUMBER.match(text, i)
        if m:
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] in '_.'):
                raise UnsafeValue(L("数の書き方が違います (%s)", "Not a plain number (%s)") % _snippet(text, i))
            v = float(m.group())
            if not math.isfinite(v):
                raise UnsafeValue(L("数が大きすぎます (%s)", "Number too large (%s)") % m.group())
            if re.fullmatch(r'-?\d+', m.group()):
                v = int(m.group())
            return v, end
    m = _IDENT.match(text, i)
    if m and m.group() in ('true', 'false'):
        return m.group() == 'true', m.end()
    raise UnsafeValue(L("装備のデータ以外の式があります (%s)", "Contains an expression that isn't gear data (%s)")
                      % _snippet(text, i))


def _parse_table(text, i, depth):
    if depth > _MAX_DEPTH:
        raise UnsafeValue(L("表の入れ子が深すぎます", "Tables are nested too deeply"))
    n = len(text)
    t = _Table()
    i += 1
    while True:
        i = _skip_ws(text, i)
        if i >= n:
            raise ValueError('{ } が閉じていません')
        if text[i] == '}':
            return t, i + 1
        key = None
        m = _IDENT.match(text, i)
        if m:
            k = _skip_ws(text, m.end())
            if k < n and text[k] == '=' and text[k + 1:k + 2] != '=':
                key = m.group()
                i = _skip_ws(text, k + 1)
        elif text[i] == '[' and text[i + 1:i + 2] not in ('[', '='):
            kval, k = _parse_value(text, _skip_ws(text, i + 1), depth)
            k = _skip_ws(text, k)
            if not isinstance(kval, str) or k >= n or text[k] != ']':
                raise UnsafeValue(L("項目の名前の書き方が違います (%s)", "Unsupported key (%s)") % _snippet(text, i))
            k = _skip_ws(text, k + 1)
            if k >= n or text[k] != '=' or text[k + 1:k + 2] == '=':
                raise UnsafeValue(L("項目の名前の書き方が違います (%s)", "Unsupported key (%s)") % _snippet(text, i))
            key = kval
            i = _skip_ws(text, k + 1)
        value, i = _parse_value(text, i, depth)
        if key is None:
            t.items.append(value)
        else:
            if key in t.fields:
                raise UnsafeValue(L("同じ項目 (%s) が 2 つあります", "The field %s appears twice") % key)
            t.fields[key] = value
        i = _skip_ws(text, i)
        if i < n and text[i] in ',;':
            i += 1
            continue
        if i < n and text[i] == '}':
            continue
        if i >= n:
            raise ValueError('{ } が閉じていません')
        raise UnsafeValue(L("値のあとに式があります (%s)", "Expression after a value (%s)") % _snippet(text, i))


def _check_str(value, field):
    if not isinstance(value, str):
        raise UnsafeValue(L("%s は文字列で書きます", "%s must be a string") % field)
    if _has_control(value):
        raise UnsafeValue(L("%s に改行などの制御文字があります", "%s contains a control character (newline, etc.)") % field)
    return value


def item_spec(value):
    """読んだ値を、装備のデータ {name, augments, augment, bag, priority} にする。許可外の項目・型は UnsafeValue。
    戻り値: (データの辞書, 表の形だったか)。"""
    if isinstance(value, str):
        return {"name": _check_str(value, "name")}, False
    if not isinstance(value, _Table):
        raise UnsafeValue(L("装備は、名前の文字列か { name=… } の表で書きます", "Gear must be a name string or a { name=… } table"))
    if value.items:
        raise UnsafeValue(L("表に、項目の名前の無い値があります", "The table has a value without a field name"))
    for k in value.fields:
        if k not in ITEM_FIELDS:
            raise UnsafeValue(L("使えない項目 (%s) があります。使えるのは %s です", "Unsupported field (%s). Allowed: %s")
                              % (k, ", ".join(ITEM_FIELDS)))
    f = value.fields
    if "name" not in f:
        raise UnsafeValue(L("装備の名前 (name) がありません", "The gear name (name) is missing"))
    spec = {"name": _check_str(f["name"], "name")}
    if "augments" in f:
        augs = f["augments"]
        if not isinstance(augs, _Table) or augs.fields:
            raise UnsafeValue(L("augments は {'…', '…'} の形で書きます", "augments must be a list like {'…', '…'}"))
        spec["augments"] = [_check_str(a, "augments") for a in augs.items]
    for k in ("augment", "bag"):
        if k in f:
            spec[k] = _check_str(f[k], k)
    if "priority" in f:
        p = f["priority"]
        if isinstance(p, bool) or not isinstance(p, (int, float)):
            raise UnsafeValue(L("priority は数で書きます", "priority must be a number"))
        spec["priority"] = p
    return spec, True


def render_item(spec, as_table):
    """装備のデータを、Lua 5.1 の表記 ("名前" か { name=…, … }) にする。"""
    if not as_table:
        return lua_quote(spec["name"])
    parts = ["name=" + lua_quote(spec["name"])]
    if "augments" in spec:
        parts.append("augments={%s}" % "".join(lua_quote(a, "'") + "," for a in spec["augments"]))
    if "augment" in spec:
        parts.append("augment=" + lua_quote(spec["augment"], "'"))
    if "bag" in spec:
        parts.append("bag=" + lua_quote(spec["bag"]))
    if "priority" in spec:
        p = spec["priority"]
        parts.append("priority=" + (str(p) if isinstance(p, int) else repr(float(p))))
    return "{ " + ", ".join(parts) + "}"      # //gs export と同じ形 ({ name="…", augments={…}})


def parse_item_raw(raw):
    """装備 1 つの Lua の表記を読む。戻り値: (データの辞書, 表の形だったか)。読めなければ ValueError (許可外は UnsafeValue)。"""
    if not isinstance(raw, str):
        raise UnsafeValue(L("装備の表記が文字列ではありません", "The gear entry isn't a string"))
    text = strip_comments(raw)
    i = _skip_ws(text, 0)
    value, j = _parse_value(text, i, 0)
    if _skip_ws(text, j) != len(text):
        raise UnsafeValue(L("装備の値のあとに余分な文字があります (%s)", "Extra text after the gear value (%s)")
                          % _snippet(text, _skip_ws(text, j)))
    return item_spec(value)


class Item:
    """装備 1 つ。raw は Lua にそのまま書ける表記 ("名前" か { name=…, augments=… })。
    raw は、受け取った表記を読んで (parse_item_raw) 作り直したもので、後から書き換えられない。
    許可していない式・項目を含む表記は ValueError (UnsafeValue)。name は、表記の中の名前。"""

    def __init__(self, slot, name, raw):
        spec, as_table = parse_item_raw(raw)
        self.slot = slot
        self.spec = spec
        self.name = spec["name"]
        self._raw = render_item(spec, as_table)

    @property
    def raw(self):
        return self._raw

    def __repr__(self):
        return 'Item(%s, %s)' % (self.slot, self.name)

    def __eq__(self, other):
        return isinstance(other, Item) and self.slot == other.slot and self.raw == other.raw

    def __hash__(self):
        return hash((self.slot, self.raw))


def item_lua(item):
    """生成する Lua に書く、装備 1 つの表記。raw を読み直して作り直す (Item 以外の物や、作ったあとに中身を差し替えた物が
    来ても、許可していない式は出さずに ValueError)。"""
    return render_item(*parse_item_raw(item.raw))


def _read_string(text, i):
    """text[i] が引用符のとき、(文字列の中身, 次の位置) を返す。"""
    quote = text[i]
    j = i + 1
    out = []
    while j < len(text):
        c = text[j]
        if c == '\\' and j + 1 < len(text):
            out.append(text[j + 1])
            j += 2
            continue
        if c == quote:
            return ''.join(out), j + 1
        if c == '\n':
            break                       # Lua の "…" は行をまたげない (閉じ忘れ)
        out.append(c)
        j += 1
    raise ValueError('文字列が閉じていません')


def _read_table(text, i):
    """text[i] == '{' のとき、対応する '}' までの文字列 (両端を含む) と次の位置を返す。"""
    depth = 0
    j = i
    while j < len(text):
        c = text[j]
        if c in ('"', "'"):
            _, j = _read_string(text, j)
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return text[i:j + 1], j + 1
        j += 1
    raise ValueError('{ } が閉じていません')


def strip_comments(text):
    """Lua のコメント (-- から行末まで・--[[ … ]] / --[==[ … ]==] の複数行) を取り除く。文字列の中の -- は残す。
    export のファイルを手で直して、装備の行をコメントアウトしていても、その装備を読まないようにするため。"""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in ('"', "'"):
            try:
                _value, j = _read_string(text, i)
            except ValueError:
                j = text.find('\n', i)          # 閉じていない引用符: その行の終わりまでをそのまま残して続ける
                j = n if j < 0 else j
            out.append(text[i:j])
            i = j
            continue
        if c == '-' and text.startswith('--', i):
            m = re.match(r'--\[(=*)\[', text[i:])
            if m:
                close = ']' + m.group(1) + ']'
                end = text.find(close, i + m.end())
                stop = n if end < 0 else end + len(close)
                out.append('\n' * text.count('\n', i, stop))   # 行番号がずれないよう、改行は残す
                i = stop
            else:
                end = text.find('\n', i)
                i = n if end < 0 else end      # 改行は残す
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def _scan(text):
    """(読めた装備 [Item, …], 読めなかったところ [コメントを除いた文字列での位置, …], コメントを除いた文字列) を返す。
    読めなかったところ = スロット名なのに値が "…" / { … } でない (ear1== など)・引用符や { } が閉じていない・
    スロットでない名前に装備の名前らしい文字列がある (lefft_ear="…" など)。"""
    text = strip_comments(text)
    items, unread = [], []
    reasons = {}        # 位置 -> 読まなかった理由 (許可していない式・項目のとき)
    i = 0
    while True:
        m = _KEY.search(text, i)
        if not m:
            break
        key = SLOT_ALIASES.get(m.group(1), m.group(1))
        j = m.end()
        if j >= len(text):
            if key in SLOTS:
                unread.append(m.start())
            break
        if key not in SLOTS:
            # スロット以外 (sets.exported = { の外側など) は、中身を読み続ける。
            # ただし装備の形の値 ("…" や { name=… }) が付いていれば、スロット名の打ち間違い (lefft_ear など)
            if key not in ('item', 'name') and (text[j] in ('"', "'") or _ITEM_TABLE.match(text, j)):
                unread.append(m.start())
                if text[j] == '{':
                    try:
                        _raw, i = _read_table(text, j)
                        continue
                    except ValueError as ex:
                        reasons[m.start()] = str(ex)
            i = j
            continue
        try:
            if text[j] in ('"', "'"):
                value, nxt = _read_string(text, j)
                name = value
            elif text[j] == '{':
                _raw, nxt = _read_table(text, j)
                if _SLOT_IN_TABLE.search(_raw):
                    raise ValueError('{ } が閉じていません')   # 閉じ忘れで、次の行のスロットまで飲み込んだ
                name = None
            elif re.match(r'empty\b', text[j:j + 6]):
                i = j + 5            # sub=empty (GearSwap の「何も着けない」) は、装備として扱わない
                continue
            else:
                unread.append(m.start())     # 変数 (gear.X など) や書き間違い (ear1== など)
                i = j
                continue
            if name is not None and '=' in name:
                # 装備の名前に = は無い (res で確認): 引用符を閉じ忘れて、同じ行の次の装備 (compact の形) まで読んだ。
                # この装備は読まず、開き引用符の次から読み直す (次の装備は、自分の閉じ引用符で正しく読める)
                unread.append(m.start())
                i = j + 1
                continue
        except ValueError:
            unread.append(m.start())     # 引用符や { } が閉じていない: この行は読まず、次の行から続ける
            nl = text.find('\n', j)
            if nl < 0:
                break
            i = nl
            continue
        end = _skip_ws(text, nxt)
        if end < len(text) and text[end] not in ",;}" and not _KEY.match(text, end):
            unread.append(m.start())
            reasons[m.start()] = L("装備の値に続く式は使えません", "Unexpected expression after gear value")
            i = nxt
            continue
        if name is not None and not name.strip():
            i = nxt          # head="" のような空の装備は、装備として扱わない
            continue
        try:
            items.append(Item(key, name, text[j:nxt]))
        except ValueError as ex:
            # 関数の呼び出し・変数・使えない項目などを含む装備は読まない (生成する Lua に式を入れない)。理由を残す
            reasons[m.start()] = str(ex)
            unread.append(m.start())
        i = nxt   # 表の中の name= や augments= は、この表の読み取りで済んでいる
    # = の書き忘れ (neck"…" / neck "…"): 行の頭か { , の直後に、スロット名と値だけが並ぶ形
    for m in _NO_EQUALS.finditer(text):
        unread.append(m.start(1))
    unread.sort()
    return items, unread, text, reasons


def parse_entries(text):
    """ファイル内の「スロット=装備」を、出てきた順に全部返す ([Item, …])。item= の行 (アイテム) は除く。
    コメント (--) の中の装備は読まない。"""
    return _scan(text)[0]


def unread_details(text):
    """装備の行らしいのに読めなかった行を [(行番号, 行の中身, 理由 または None), …] で返す。
    理由は、許可していない式・項目を含むために読まなかったとき (None は書き間違い)。"""
    _items, unread, stripped, reasons = _scan(text)
    out = []
    for pos in unread:
        no = stripped.count('\n', 0, pos) + 1
        if not out or out[-1][0] != no:
            # 行の中身は、読めなかったスロット名から行の終わりまで (1 行に全部書いたファイルでも、どの装備か分かるように)
            end = stripped.find('\n', pos)
            out.append((no, stripped[pos:end if end >= 0 else len(stripped)].strip(), reasons.get(pos)))
        elif reasons.get(pos) and not out[-1][2]:
            out[-1] = (out[-1][0], out[-1][1], reasons[pos])
    return out


def unread_lines(text):
    """装備の行らしいのに読めなかった行を [(行番号, 行の中身), …] で返す (手で直したときの書き間違いを知らせるため)。"""
    return [(no, s) for no, s, _why in unread_details(text)]


def rejected_lines(text):
    """許可していない式・項目を含むので読まなかった装備の行 [(行番号, 行の中身, 理由), …]。"""
    return [d for d in unread_details(text) if d[2]]


def parse_equipped_set(text):
    """装備中のセットを {スロット: Item} で返す。同じスロットが複数あれば、最初のものを使う。"""
    result = {}
    for it in parse_entries(text):
        result.setdefault(it.slot, it)
    return result


def parse_inventory(text):
    """所持品の一覧を {スロット: [Item, …]} で返す (重複は除く)。"""
    result = {}
    for it in parse_entries(text):
        lst = result.setdefault(it.slot, [])
        if it not in lst:
            lst.append(it)
    return result


def looks_like_inventory(text):
    """同じスロットが 2 回以上出る、または item= の行があれば、所持品の一覧とみなす。"""
    seen = set()
    for it in parse_entries(text):
        if it.slot in seen:
            return True
        seen.add(it.slot)
    return bool(re.search(r'^\s*item\s*=', strip_comments(text), re.M))


def read_file(path):
    with open(path, 'rb') as f:
        data = f.read()
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        # 日本語クライアントの書き出しはCP932の場合もある。両方で読めなければ呼び出し元に伝える。
        try:
            return data.decode('cp932')
        except UnicodeDecodeError as ex:
            raise OSError(L("UTF-8・CP932のどちらでも読めません: ", "Cannot decode as UTF-8 or CP932: ") + str(path) + " (" + str(ex) + ")") from ex


def weapon_candidates(inventory, slot, resdb=None):
    """所持品の一覧 (parse_inventory の結果) から、そのスロットに使える武器の候補を返す。
    メイン = main の行・サブ = sub の行 + main の行 (片手武器を二刀流で持つため)・遠隔 = range の行・矢弾 = ammo の行。"""
    # //gs export all は、片手武器 (ブルトガングなど) を sub= として書き出すので、メインの候補には sub の行も入れる。
    # res があれば、メインに装備できないもの (盾・グリップ) は除く
    keys = {"main": ["main", "sub"], "sub": ["sub", "main"], "range": ["range"], "ammo": ["ammo"]}.get(slot, [])
    out = []
    for key in keys:
        for it in inventory.get(key, []):
            if slot == "main" and key == "sub" and resdb is not None:
                mask = resdb.item_slots(it.name)
                if mask is not None and not (mask & 1):
                    continue
            cand = Item(slot, it.name, it.raw)
            if cand not in out:
                out.append(cand)
    return out
