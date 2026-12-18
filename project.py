# -*- coding: utf-8 -*-
"""キットの作業内容 (どのセットに、どの export を割り当てたか)。画面から独立していて、テストできる。

割り当て・技ごとの追加・武器の切り替えは、**ジョブごとに別々**に持つ (SMN で登録したものが COR に出ることはない)。
"""
import datetime
import json
import os
import re
import shutil
import tempfile
import time

import choices as CH
import export_parser as EP
from i18n import L, is_en
import generator as G
import resdb as R
import set_catalog as C

# 「技ごとの追加」の種類 (C.CUSTOM_KINDS と同じ順) と、引く res の表
KIND_KEYS = ["ws", "ja", "magic", "pet", "received"]
RECEIVED_KIND = 4                 # 被強化の装備 (sets.midcast.IncreasedPhalanx など。[ ] ではなく . で付く)
JA_KIND = 1                       # KIND_KEYS / C.CUSTOM_KINDS の中の「ジョブアビリティ」の位置
BUFF_BASE = "sets.buff"
BUFF_HELP = ("アビリティの強化が付いている間、着たままにする装備です。強化が付くと待機と戦闘中の装備に重ねて着て、"
             "切れると元に戻ります (アビリティ強化の装備から追加したものです)。")
MERIT_HELP = ("メリットポイントで覚える特性 (最適化・微調整など) を強化する装備です。メリットポイントを振っていないと効果が無いので、"
              "初めは使いません。振ってあるときだけ、ゲームで //gs c cycle MeritGear を押して On にすると、"
              "待機と戦闘中の装備に重ねて着ます (からくり士・竜騎士は、ペットを出している間だけ)。")
BUFF_HELP_EN = ("Gear kept on while the ability's effect is active. It's layered over your idle and engaged sets when the "
                "buff starts and removed when it wears off (added from the ability gear list).")
MERIT_HELP_EN = ("Gear that enhances a merit trait (Optimization, Fine-Tuning, etc.). It does nothing unless you've put merits "
                 "into that trait, so it starts off. If you have, use //gs c cycle MeritGear in game to turn it On and it's "
                 "layered over your idle and engaged sets (for PUP and DRG, only while your pet is out).")
# 一覧に無い、まとめのセット (ability_gear.json の set_path) の英語の表示名
SPECIAL_SET_TITLES_EN = {"sets.Stormsurge": "Stormsurge feet (when casting storm spells)"}


def _discard_partial(path, original):
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError as ex:
        raise OSError(L("%s。未完成ファイル %s の削除にも失敗: %s",
                        "%s. Also failed to remove incomplete file %s: %s") % (original, path, ex)) from original


def atomic_write(path, text, newline=None):
    """同じフォルダーの一時ファイルに書いてから置き換える。書き込みの途中で落ちても、今のファイルは空にならない。"""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".gsk_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
        for i in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == 4:
                    raise
                time.sleep(0.1)  # ウイルス対策・同期のソフトが、ほんの少しのあいだ置き換え先をつかんでいることがある
    except BaseException as ex:
        _discard_partial(tmp, ex)
        raise


# セットのパスの確かめ方 (生成する Lua の式に使うので、決まった形だけを受け付ける)
valid_set_path = G.valid_set_path

# Windows で、拡張子があっても使えないファイル名
_RESERVED_NAMES = ({"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)})
BUFF_PHASES = ("idle", "precast", "midcast", "both")
BUFF_KINDS = ("Magic", "WeaponSkill", "Ranged Attack")


def safe_output_path(data_dir, filename):
    """data_dir の直下の filename の、正規化した絶対パスを返す。フォルダーの外を指すもの (.. ・絶対パス・区切り文字・ドライブ)、
    Windows の予約名 (CON・NUL・COM1 など)、末尾の点や空白、制御文字は ValueError。"""
    if not isinstance(filename, str) or not filename or filename in (".", ".."):
        raise ValueError(L("書き出すファイル名が空です。", "The output file name is empty."))
    if (any(ch in filename for ch in '/\\:*?"<>|') or any(ord(ch) < 32 for ch in filename)
            or filename.endswith((".", " ")) or os.path.isabs(filename)):
        raise ValueError(L("書き出すファイル名 (%s) が使えません。", "The output file name (%s) can't be used.") % filename)
    if filename.split(".")[0].strip().upper() in _RESERVED_NAMES:
        raise ValueError(L("書き出すファイル名 (%s) は Windows の予約名です。", "The output file name (%s) is reserved by Windows.") % filename)
    base = os.path.realpath(data_dir)
    path = os.path.realpath(os.path.join(base, filename))
    if os.path.normcase(os.path.dirname(path)) != os.path.normcase(base):
        raise ValueError(L("書き出し先 (%s) が、選んだフォルダーの外です。", "The output (%s) is outside the chosen folder.") % path)
    return path


def _backup_path(data_dir, name, stamp):
    """既存のファイルと重ならないバックアップの名前を決めて、空のファイルで確保する (同じ秒に何度出力しても、前の版を消さない)。"""
    n = 1
    while True:
        cand = safe_output_path(data_dir, "%s.%s%s.bak" % (name, stamp, "" if n == 1 else "_%d" % n))
        try:
            with open(cand, "xb"):
                return cand
        except FileExistsError:
            n += 1
            if n > 1000:
                raise OSError(L("バックアップの名前を決められませんでした。", "Couldn't pick a backup file name."))


# インパクトを唱えられる胴 (res/items.lua 11363 トワイライトプリス・23799 クレパスクラプリス。
# item_descriptions に「インパクト使用可能」)。GearSwap と同じく、英語名は大文字小文字を区別しない
IMPACT_BODIES = {"twilight cloak", "トワイライトプリス", "crepuscular cloak", "クレパスクラプリス"}


def _key_name(path):
    """sets.x['Name'] の Name (無ければ空)。"""
    if path.endswith("']") and "['" in path:
        return path[path.index("['") + 2:-2].replace("\\'", "'").replace("\\\\", "\\")
    return ""


_SET_ABILITY_EN = None


def _ability_en_for_set(path):
    """ability_gear.json で set_path がこの path のアビリティの英語名 (無ければ None)。"""
    global _SET_ABILITY_EN
    if _SET_ABILITY_EN is None:
        import ability_gear as AG
        _SET_ABILITY_EN = {}
        for lst in AG.load().values():
            for e in lst:
                if e.get("set_path"):
                    _SET_ABILITY_EN.setdefault(e["set_path"], e.get("ability_en"))
    return _SET_ABILITY_EN.get(path)


def _split_camel(s):
    """FineTuning → Fine Tuning"""
    return "".join((" " + ch if ch.isupper() and i else ch) for i, ch in enumerate(s))


class JobData:
    """1 つのジョブの作業内容。"""

    def __init__(self):
        self.assignments = {}      # path -> {slot: Item}
        self.custom = []           # [(path, 表示名, 日本語名の別名のパス または None)]  技ごとの追加
        self.weapons = {}          # スロット (main/sub/range) -> [Item, ...]  武器の切り替え
        self.buffs = {}            # sets.buff のパス -> (バフ番号, 英語名, 日本語名)  効果中ずっと着る装備
        self.lockstyle = None      # ロックスタイル番号 (ゲームの装備セットの番号)。None なら使わない
        self.received_manual = set()   # 被強化の装備のうち、自動で着替えないもの (例: {"IncreasedPhalanx"})
        self.ammo = {}             # 矢弾の役目 (physical/magical/quickdraw) -> Item  (狩人・コルセア)
        self.ws_ammo = {}          # WS の英語名 -> Item  特殊弾 (その WS だけで使う弾)
        self.dummy_songs = None    # 吟遊詩人の下歌。未設定と、利用者が全曲外した状態を区別する
        self.three_stage = False   # ナイト: 3 段階の着替え (ファストキャスト → 詠唱中断 → 着弾の装備) を使うか
        self.fc_state = "pending"  # auto: 計算値、manual: 手入力、pending: 未確定、legacy: 旧版の未確認値
        self.fast_cast = 0         # ナイト: 3 段階の着替えの計算に使う、装備のファストキャスト (%)
        self.pup_auto = False      # からくり士: オートマトンの技の装備を先に着る (自動の事前着替え) を入れるか
        self.auto_waist = False    # 精霊魔法で、属性帯 (八輪の帯) とオルペウスサッシュを自動で選ぶか

    def fc_items(self, job, include, path):
        cycle, keep = G.weapon_slots(job, self.weapons, self.ammo or self.ws_ammo)
        return {s: it for s, it in self.assignments.get(path, {}).items()
                if G.output_slot(s, include, cycle, keep)}

    def fc_specs(self, job, include):
        # ケアルの詠唱開始は通常に重ねるため、実際に異なる部位だけを比較する。
        normal = {s: it.spec for s, it in self.fc_items(job, include, "sets.precast.FC").items()}
        cure = self.fc_items(job, include, "sets.precast.FC.Cure") if job == "PLD" else {}
        return normal, {s: it.spec for s, it in cure.items() if it.spec != normal.get(s)}

    def check_fc_change(self, job, include, before):
        if before != self.fc_specs(job, include):
            self.fast_cast, self.fc_state = 0, "pending"


class Project:
    def __init__(self, job="SMN"):
        self.job = job
        self._include_weapons = False
        self.resdb = None          # 日本語名 → 英語名を引くための res (無くても動く)
        self._jobs = {}            # ジョブの略称 -> JobData
        self.load_warnings = []    # 作業のファイルを読んだとき、確かめて外したもの (画面に出す)
        self.alias_warnings = []   # 日本語版の出力で別名を補えなかった項目

    # --- ジョブ ---
    def _cur(self):
        return self._jobs.setdefault(self.job, JobData())

    @property
    def assignments(self):
        return self._cur().assignments

    @property
    def custom(self):
        return self._cur().custom

    @custom.setter
    def custom(self, value):
        self._cur().custom = value

    @property
    def weapons(self):
        return self._cur().weapons

    @property
    def lockstyle(self):
        return self._cur().lockstyle

    def set_lockstyle(self, value):
        """ロックスタイル番号を決める。1〜200 の整数 (文字でもよい)。空・範囲外は使わない (None)。戻り値: 決まった番号か None。"""
        try:
            n = int(str(value).strip())
        except (TypeError, ValueError):
            n = None
        if n is not None and not (1 <= n <= 200):
            n = None
        self._cur().lockstyle = n
        return n

    def set_received_auto(self, name, auto):
        """被強化の装備 (name = IncreasedPhalanx など) を、魔法に反応して自動で着替えるか。"""
        if auto:
            self._cur().received_manual.discard(name)
        else:
            self._cur().received_manual.add(name)

    def received_auto(self, name):
        return name not in self._cur().received_manual

    def set_job(self, job):
        """ジョブを変える。割り当ては、ジョブごとに別々に持つので、ほかのジョブの内容は出ない (戻すと、元に戻る)。"""
        self.job = job

    def has_work(self, job):
        """そのジョブに、何か割り当て・追加・武器があるか。"""
        d = self._jobs.get(job)
        return bool(d and (any(d.assignments.values()) or d.custom or any(d.weapons.values()) or d.lockstyle
                           or d.ammo or d.ws_ammo or d.dummy_songs))

    def has_changes(self, job):
        """そのジョブに、割り当てなど (has_work) か、既定から変えた設定 (ファストキャスト・3 段階の着替え・からくり士の
        自動の事前着替え・属性帯の自動選択・被強化の手動・効果中の装備) があるか。保存と、閉じるときの判定に使う。"""
        d = self._jobs.get(job)
        return bool(self.has_work(job) or (d and (d.buffs or d.received_manual or d.three_stage or d.fast_cast or d.fc_state != "pending"
                                                  or d.pup_auto or d.auto_waist)))

    def set_resdb(self, resdb):
        self.resdb = resdb

    # --- 一覧 ---
    def entries(self):
        """画面に出すセットの一覧 [{path, title, help, verified, custom}]"""
        rows = []
        for e in C.sets_for_job(self.job):
            rows.append(dict(path=e["path"], title=C.title(e), help=C.help_text(e),
                             verified=e.get("verified", False), custom=False, alias=e.get("alias"),
                             weapon_slot=e.get("weapon_slot"), ammo_role=e.get("ammo_role")))
        listed = {r["path"] for r in rows}
        for path, label, _alias in self.custom:
            if path in listed:
                continue    # 一覧に同じセットがある (前の版で技ごとの追加に足したインパクトなど) ときは 1 行にまとめる
            title = label if not is_en() else self._custom_title_en(path)
            rows.append(dict(path=path, title=title, help=self._custom_help(path),
                             verified=False, custom=True))
        return rows

    def _custom_title_en(self, path):
        """技ごとの追加の英語の表示名を、path から作る (保存してある表示名は日本語のため)。"""
        name = _key_name(path)
        if path.startswith(BUFF_BASE + "["):
            b = self._cur().buffs.get(path)
            phase = b[3] if b and len(b) > 3 else "idle"
            if phase == "idle":
                return "While active: %s" % name
            act = {"WeaponSkill": "weapon skills", "Ranged Attack": "ranged attacks"}.get(b[4] if len(b) > 4 else "Magic", "spells")
            return "While active, for %s: %s" % (act, name)
        if path.startswith("sets.midcast.Increased"):
            return "%s: %s" % (C.CUSTOM_KINDS_EN[RECEIVED_KIND][0], C.received_label(path[len("sets.midcast."):]))
        if path.startswith(G.MERIT_BASE + "."):
            return "Merit gear: %s" % (_ability_en_for_set(path) or _split_camel(path[len(G.MERIT_BASE) + 1:]))
        if path in SPECIAL_SET_TITLES_EN:
            return SPECIAL_SET_TITLES_EN[path]
        for i, (base, _n, _t) in enumerate(C.CUSTOM_KINDS):
            if path.startswith(base + "["):
                return "%s: %s" % (C.CUSTOM_KINDS_EN[i][0], name)
        if path.startswith("sets.precast.") and name:
            return "%s: %s" % (C.CUSTOM_KINDS_EN[JA_KIND][0], name)
        if path.startswith("sets.precast."):
            t = path[len("sets.precast."):]
            return "%s (all)" % CH.JA_TYPE_NAMES_EN.get(t, _split_camel(t))
        return name or path

    def _custom_help(self, path):
        if path.startswith(BUFF_BASE + "["):
            return L(BUFF_HELP, BUFF_HELP_EN)
        if path.startswith("sets.midcast.Increased"):
            return C.received_help()
        if path.startswith(G.MERIT_BASE + "."):
            return L(MERIT_HELP, MERIT_HELP_EN)
        for i, (base, name, text) in enumerate(C.CUSTOM_KINDS):
            if path.startswith(base + "["):
                return C.kind_help(i)
        if path.startswith("sets.precast.") and path.endswith("]"):
            # 種類のセットの中の技 (sets.precast.CorsairRoll['…'] など) は、アビリティの説明
            return C.kind_help(JA_KIND)
        return L("技ごとの追加のセットです。", "A set added per skill.")

    @property
    def include_weapons(self):
        return self._include_weapons

    @include_weapons.setter
    def include_weapons(self, value):
        # 武器出力の設定は全ジョブで共通。
        if value != self._include_weapons:
            for job, data in self._jobs.items():
                data.check_fc_change(job, value, data.fc_specs(job, self._include_weapons))
            self._include_weapons = value

    def fc_items(self, path="sets.precast.FC"):
        return self._cur().fc_items(self.job, self.include_weapons, path)

    @property
    def cure_fc_differs(self):
        return self.job == "PLD" and bool(self._cur().fc_specs(self.job, self.include_weapons)[1])

    # --- 割り当て ---
    def assign(self, path, items):
        """items: {slot: Item}。空なら割り当てを外す。"""
        if path.startswith(("weapons:", "ammo:")):
            return     # 武器の切り替えは add_weapon・矢弾は set_ammo / set_ws_ammo で足す
        before = self._cur().fc_specs(self.job, self.include_weapons) if path in ("sets.precast.FC", "sets.precast.FC.Cure") else None
        if items:
            self.assignments[path] = dict(items)
        else:
            self.assignments.pop(path, None)
        if before is not None:
            self._cur().check_fc_change(self.job, self.include_weapons, before)

    def clear(self, path):
        if path.startswith("weapons:"):
            before = self._cur().fc_specs(self.job, self.include_weapons)
            self.weapons.pop(path.split(":", 1)[1], None)
            self._cur().check_fc_change(self.job, self.include_weapons, before)
            return
        if path.startswith("ammo:"):
            role = path.split(":", 1)[1]
            if role == "special":
                self._cur().ws_ammo.clear()
            else:
                self._cur().ammo.pop(role, None)
            return
        self.assign(path, {})

    def is_assigned(self, path):
        if path.startswith("weapons:"):
            return bool(self.weapons.get(path.split(":", 1)[1]))
        if path.startswith("ammo:"):
            role = path.split(":", 1)[1]
            return bool(self._cur().ws_ammo if role == "special" else self._cur().ammo.get(role))
        return bool(self.assignments.get(path))

    def _base_for(self, kind_index, en):
        """セットの置き場。アビリティのうち、res の種類が JobAbility 以外 (コルセアのロール・踊り子のワルツなど) は、
        Mote-Include が sets.precast.<種類> の中で探す (種類のセットがあると sets.precast.JA を見ない) ので、そこに置く。"""
        base = C.CUSTOM_KINDS[kind_index][0]
        if kind_index == JA_KIND and self.resdb is not None and self.resdb.available():
            t = self.resdb.ability_type(en)
            # PetCommand (獣使いのほんきだせ・しじをさせろ など) は、一覧に元から sets.precast.JA['Sic'] などがあるので JA のまま
            # (sets.precast.PetCommand を作らなければ、Mote は JA を見る)
            if t and t not in ("JobAbility", "WeaponSkill", "PetCommand"):
                base = "sets.precast.%s" % t
        return base

    def resolve(self, kind_index, name):
        """入れた名前 (日本語・英語) を、(状態, 英語名, 日本語名) にする。状態: "ok" / "empty" / "notfound"。追加はしない。"""
        name = (name or "").strip()
        if not name:
            return "empty", None, None
        ascii_only = all(ord(ch) < 128 for ch in name)
        if kind_index == RECEIVED_KIND:
            for en, ja, _ids, _aoe in C.RECEIVED:
                if name in (en, ja) or ja.startswith(name):
                    return "ok", en, ja
            return "notfound", None, None
        if self.resdb is not None and self.resdb.available():
            found = self.resdb.names(KIND_KEYS[kind_index], name)
            if found:
                return "ok", found[0][0], found[0][1]
        if not ascii_only:
            return "notfound", None, None
        return "ok", name, None

    def path_for(self, kind_index, en):
        """技ごとの追加のセットのパス (種類のセットに置くものも含む)。"""
        if kind_index == RECEIVED_KIND:
            return "sets.midcast.%s" % en
        return G.make_key(self._base_for(kind_index, en), en)

    def add_custom(self, kind_index, name):
        """技ごとの追加。戻り値: (状態, path)。状態: "ok" / "empty" / "dup" / "notfound"。
        日本語名を入れたときは、res から英語名を引き、英語名のセットと、日本語名の別名の両方を作る
        (標準の Mote-Include は英語名で探す)。res で見つからない日本語名は "notfound"。英語名は、そのまま使う。"""
        name = (name or "").strip()
        if not name:
            return "empty", None
        base, label, _ = C.CUSTOM_KINDS[kind_index]
        en, ja = name, None
        ascii_only = all(ord(ch) < 128 for ch in name)
        if self.resdb is not None and self.resdb.available():
            found = self.resdb.names(KIND_KEYS[kind_index], name)
            if found:
                en, ja = found[0]
            elif not ascii_only:
                return "notfound", None
        elif not ascii_only:
            return "notfound", None
        base = self._base_for(kind_index, en)
        path = G.make_key(base, en)
        if any(p == path for p, _l, _a in self.custom) or self._listed(path):
            return "dup", None
        alias = G.make_key(base, ja) if ja and ja != en else None
        shown = "%s (%s)" % (ja, en) if alias else en
        self.custom.append((path, "%s: %s" % (label, shown), alias))
        return "ok", path

    def add_pair(self, kind_index, en, ja):
        """一覧から選んだ技を足す (英語名と日本語名が、すでに分かっているとき)。戻り値: "ok" / "dup"。"""
        _b, label, _ = C.CUSTOM_KINDS[kind_index]
        if kind_index == RECEIVED_KIND:
            path = self.path_for(kind_index, en)
            if any(p == path for p, _l, _a in self.custom):
                return "dup"
            self.custom.append((path, "%s: %s" % (label, ja or en), None))
            return "ok"
        base = self._base_for(kind_index, en)
        path = G.make_key(base, en)
        if any(p == path for p, _l, _a in self.custom) or self._listed(path):
            return "dup"
        alias = G.make_key(base, ja) if ja and ja != en else None
        shown = "%s (%s)" % (ja, en) if alias else en
        self.custom.append((path, "%s: %s" % (label, shown), alias))
        return "ok"

    def is_entrust_key(self, path):
        """GEO のインデ用セットに重なる Lua キー。引用符は valid_set_path で統一済み。"""
        return self.job == "GEO" and path in (
            "sets.midcast.Entrust", "sets.midcast['Entrust']", "sets['midcast'].Entrust", "sets['midcast']['Entrust']")

    def _listed(self, path):
        """一覧 (set_catalog) に、同じパスのセットがあるか (インパクトの sets.midcast['Impact'] など)。"""
        return self.is_entrust_key(path) or any(e["path"] == path for e in C.sets_for_job(self.job))

    def impact_warnings(self):
        """インパクトのセットの注意 (「Lua を作る」で知らせる)。頭を割り当てた・胴がインパクトを唱えられるプリスでない。"""
        out = []
        for path in C.IMPACT_SETS:
            items = self.assignments.get(path)
            if not items or not self._listed(path):
                continue
            title = next(C.title(e) for e in C.sets_for_job(self.job) if e["path"] == path)
            if items.get("head"):
                out.append(L("%s: 頭に「%s」が入っています。プリスは頭の枠も使うので、頭は空けてください。",
                             "%s: the head slot has \"%s\". The cloak covers the head slot too, so leave it empty.")
                           % (title, items["head"].name))
            body = items.get("body")
            if not body or (body.name or "").lower() not in IMPACT_BODIES:
                out.append(L("%s: 胴がトワイライトプリス (またはクレパスクラプリス) ではありません。着ていないと、インパクトを唱えられません。",
                             "%s: the body slot isn't Twilight Cloak (or Crepuscular Cloak). Impact can't be cast without it.")
                           % title)
        return out

    def remove_custom(self, path):
        self.custom = [c for c in self.custom if c[0] != path]
        self.assignments.pop(path, None)
        self._cur().buffs.pop(path, None)
        if path.startswith("sets.midcast.Increased"):
            self._cur().received_manual.discard(path[len("sets.midcast."):])

    # --- アビリティ強化の装備 ---
    def add_ability_gear(self, entry, item):
        """アビリティ強化の装備 (ability_gear.json のエントリ) の 1 つを、そのアビリティのセットの、その部位に割り当てる。
        使う瞬間だけ着るもの (use) は sets.precast.JA['英語名'] (+ 日本語名の別名)・効果中ずっと着るもの (while_active) は
        sets.buff['英語名']。すでに同じ部位があれば、置き換える。戻り値: セットのパス。"""
        en, ja = entry["ability_en"], entry["ability_ja"]
        if entry.get("set_path"):
            # 複数の技を 1 つのセットでまとめて扱うもの (例: マニューバ 8 種 = sets.precast.JA.Maneuver)。一覧に元からある場面へ入れる
            path = entry["set_path"]
            known = {e["path"] for e in C.sets_for_job(self.job)}
            if path not in known and not any(p == path for p, _l, _a in self.custom):
                # 一覧に無いセット (sets.merit.* など) は、技ごとの追加として一覧に出す (割り当てを外す・削除ができるように)
                self.custom.append((path, entry.get("set_label") or ("メリット特性の装備: %s" % ja), None))
        elif entry.get("timing") in ("while_active", "cast") and entry.get("buff"):
            buff = entry["buff"]
            # 効果中ずっと (待機・戦闘中に重ねる) は "idle"・魔法を唱えるとき (学者の章など) は "precast" / "midcast"
            phase = entry.get("cast_phase", "midcast") if entry["timing"] == "cast" else "idle"
            path = G.make_key(BUFF_BASE, buff["en"])
            if not any(p == path for p, _l, _a in self.custom):
                shown = "%s (%s)" % (ja, en) if ja != en else en
                act = {"WeaponSkill": "ウェポンスキル", "Ranged Attack": "遠隔攻撃"}.get(entry.get("cast_on"), "魔法")
                label = "効果中の装備" if phase == "idle" else "効果中に%sをするときの装備" % act
                self.custom.append((path, "%s: %s" % (label, shown), None))
            kind = entry.get("cast_on", "Magic")     # 効果中に着る行動: Magic / WeaponSkill / Ranged Attack
            self._cur().buffs[path] = (int(buff["id"]), buff["en"], buff["ja"], phase, kind)
        else:
            self.add_pair(JA_KIND, en, ja)       # すでにあれば、何もしない
            path = G.make_key(self._base_for(JA_KIND, en), en)
        slots = self.assignments.setdefault(path, {})
        slots[item.slot] = item
        return path

    # --- 武器の切り替え ---
    def add_weapon(self, slot, item):
        """武器を足す。同じ装備 (名前もオーグメントも同じ) がすでにあれば、足さずに False。"""
        lst = self.weapons.setdefault(slot, [])
        if any(it.raw == item.raw for it in lst):
            return False
        before = self._cur().fc_specs(self.job, self.include_weapons)
        lst.append(item)
        self._cur().check_fc_change(self.job, self.include_weapons, before)
        return True

    # --- 矢弾 (狩人・コルセア) ---
    @property
    def ammo(self):
        return self._cur().ammo

    @property
    def ws_ammo(self):
        return self._cur().ws_ammo

    def set_ammo(self, role, item):
        """矢弾の役目 (physical/magical/quickdraw) に、1 つ決める (置き換え)。"""
        self._cur().ammo[role] = EP.Item("ammo", item.name, item.raw)

    def set_ws_ammo(self, ws_en, item):
        """特殊弾: その WS だけで使う弾を決める。item が None なら外す。"""
        if item is None:
            self._cur().ws_ammo.pop(ws_en, None)
        else:
            self._cur().ws_ammo[ws_en] = EP.Item("ammo", item.name, item.raw)

    # --- 属性帯・オルペウスサッシュの自動選択 ---
    @property
    def dummy_songs(self):
        return list(self._cur().dummy_songs or [])

    def set_dummy_songs(self, names):
        if self.job != "BRD":
            return
        if names is None:
            self._cur().dummy_songs = None
            return
        if not isinstance(names, list):
            self._warn("BRD", "dummy_songs", L("配列でないので読みません", "not a list, skipped"))
            return
        songs = []
        for name in names:
            if isinstance(name, str):
                name = name.strip(" ")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 '.-]*", name):
                self._warn("BRD", "dummy_songs", L("不正な曲名を除きました", "skipped an invalid song name"))
            elif name not in songs:
                songs.append(name)
        if songs or not names:
            self._cur().dummy_songs = songs

    @property
    def auto_waist(self):
        return self._cur().auto_waist

    def set_auto_waist(self, on):
        self._cur().auto_waist = bool(on)

    # --- からくり士の自動の事前着替え ---
    @property
    def pup_auto(self):
        return self._cur().pup_auto

    def set_pup_auto(self, on):
        self._cur().pup_auto = bool(on)

    # --- ナイトの 3 段階の着替え ---
    @property
    def three_stage(self):
        return self._cur().three_stage

    def set_three_stage(self, on):
        self._cur().three_stage = bool(on)

    @property
    def fast_cast(self):
        return self._cur().fast_cast

    @property
    def fc_state(self):
        return self._cur().fc_state

    @property
    def fc_confirmed(self):
        return self.fc_state in ("auto", "manual")

    def set_fast_cast(self, value, state="manual"):
        text = str(value).strip()
        if not re.fullmatch(r"-?\d{1,3}\s*[%％]?", text) or state not in ("auto", "manual", "pending", "legacy"):
            raise ValueError(L("FCは-10〜999の整数で入力してください。", "Enter a whole Fast Cast value from -10 to 999."))
        n = int(text.rstrip("%％"))
        if not -10 <= n <= 999:
            raise ValueError(L("FCは-10〜999の範囲で入力してください。", "Fast Cast must be between -10 and 999."))
        self._cur().fast_cast = n
        self._cur().fc_state = "pending" if state == "auto" and self.cure_fc_differs else state
        return n

    # --- 出力 ---
    def _relocate_custom(self):
        """古い作業 (種類のセットに置く前に保存したもの) の sets.precast.JA['…'] を、正しい置き場所へ移す。
        例: sets.precast.JA['Tactician\\'s Roll'] → sets.precast.CorsairRoll['Tactician\\'s Roll']。割り当てと別名も移す。"""
        if self.resdb is None or not self.resdb.available():
            return
        ja_base = C.CUSTOM_KINDS[JA_KIND][0]
        prefix = ja_base + "['"
        moved = []
        for path, label, alias in self.custom:
            if path.startswith(prefix) and path.endswith("']"):
                en = path[len(prefix):-2].replace("\\'", "'").replace("\\\\", "\\")
                base = self._base_for(JA_KIND, en)
                if base != ja_base:
                    new_path = G.make_key(base, en)
                    new_alias = None
                    if alias and alias.startswith(prefix):
                        new_alias = base + alias[len(ja_base):]
                    if path in self.assignments:
                        self.assignments[new_path] = self.assignments.pop(path)
                    moved.append((path, (new_path, label, new_alias)))
                    continue
            moved.append((path, (path, label, alias)))
        self.custom = [c for _old, c in moved]

    def _geo_aliases(self, aliases, ordered):
        """res 無しで英名だけを登録した作業。日本語版の出力にだけ別名を足す。"""
        db = self.resdb
        for path, _label, alias in self.custom:
            if alias or not ordered.get(path):
                continue
            if path == "sets.precast.JA['Entrust']":
                kind, base = "ja", "sets.precast.JA"
            elif path.startswith("sets.midcast['Indi-"):
                kind, base = "magic", "sets.midcast"
            else:
                continue
            name = _key_name(path)
            if not db or not db.available():
                self.alias_warnings.append("%s の日本語名を追加できません。Windower の res フォルダーを確認してください。" % name)
                continue
            pairs = db.names(kind, name)
            if len(pairs) != 1 or db.names(kind, pairs[0][1]) != pairs:
                table = "job_abilities" if kind == "ja" else "spells"
                self.alias_warnings.append("res/%s.lua で %s の日本語名を特定できないため、英名だけで出力します。" % (table, name))
                continue
            en, ja = pairs[0]
            valid_name = ja == "エントラスト" if kind == "ja" else ja.startswith("インデ") and len(ja) > 3
            if en != name or "\ufffd" in ja or not valid_name:
                self.alias_warnings.append("res の名前が %s に対応しないため、英名だけで出力します。" % name)
                continue
            target = G.make_key(base, ja)
            if target in ordered or target in aliases:
                self.alias_warnings.append("%s の日本語名が既存の %s と重なるため、別名を追加しません。" % (name, target))
                continue
            aliases[target] = path

    def to_lua(self):
        """今のジョブの内容だけを出力する。"""
        if self.job == "PLD" and self.three_stage and not self.fc_confirmed:
            raise ValueError(L("FCが未確定です。装備から再計算するか、確認した合計を入力してください。",
                               "Fast Cast is unconfirmed. Recalculate or enter the verified total."))
        self._relocate_custom()
        order = [e["path"] for e in self.entries()]
        ordered = {}
        for p in order:
            if p in self.assignments:
                ordered[p] = self.assignments[p]
        # 一覧に無いセット (キットの更新で外した項目に、前に割り当てたもの) は出力しない。作業のファイルには残す
        self.orphans = [p for p in self.assignments if p not in ordered and self.assignments[p]]
        aliases = {alias: path for path, _l, alias in self.custom if alias}
        for e in self.entries():
            if e.get("alias"):
                aliases[e["alias"]] = e["path"]
        self.alias_warnings = []
        if self.job == "GEO" and not is_en():
            self._geo_aliases(aliases, ordered)
        buffs = [(p, b[0], b[1], b[2], b[3] if len(b) > 3 else "idle", b[4] if len(b) > 4 else "Magic")
                 for p, b in self._cur().buffs.items()]
        return G.build_lua(self.job, ordered, include_weapons=self.include_weapons, aliases=aliases, weapons=self.weapons,
                           buffs=buffs, lockstyle=self._cur().lockstyle,
                           received_manual=self._cur().received_manual,
                           ammo=self._cur().ammo, ws_ammo=self._cur().ws_ammo,
                           pld_three_stage=self._cur().three_stage, pld_fast_cast=self._cur().fast_cast,
                           pup_auto=self._cur().pup_auto, auto_waist=self._cur().auto_waist,
                           **({"dummy_songs": self.dummy_songs} if self.job == "BRD" else {}))

    def write_lua(self, data_dir):
        """data_dir/<ジョブ>.lua に書く。既にあれば、同じ場所にバックアップを取ってから。(path, backup または None) を返す。
        Lua は先に全部作ってから書く (作る途中で失敗しても、今のファイルを空にしない)。
        ジョブが FF11 のジョブの略称でないとき・書き出し先が data_dir の外になるときは ValueError。
        バックアップの名前は、既存のファイルと重ならないよう、同じ秒なら _2・_3 … を付ける。"""
        if self.job not in C.ALL_JOBS:
            raise ValueError(L("ジョブ (%s) が FF11 のジョブの略称ではありません。", "The job (%s) isn't an FFXI job code.") % self.job)
        path = safe_output_path(data_dir, "%s.lua" % self.job)
        text = self.to_lua()
        backup = None
        if os.path.exists(path):
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = _backup_path(data_dir, "%s.lua" % self.job, stamp)
            try:
                shutil.copy2(path, backup)
            except BaseException as ex:
                _discard_partial(backup, ex)
                raise
        atomic_write(path, text, newline="\n")
        return path, backup

    # --- 保存 / 読み込み (作業のやり直し用・全ジョブぶん) ---
    @staticmethod
    def _job_to_dict(d):
        return dict(custom=d.custom, buffs={p: list(b) for p, b in d.buffs.items()},
                    assignments={p: {s: it.raw for s, it in items.items()} for p, items in d.assignments.items()},
                    weapons={slot: [it.raw for it in lst] for slot, lst in d.weapons.items() if lst},
                    lockstyle=d.lockstyle, received_manual=sorted(d.received_manual),
                    ammo={r: it.raw for r, it in d.ammo.items()}, ws_ammo={w: it.raw for w, it in d.ws_ammo.items()},
                    three_stage=d.three_stage, fast_cast=d.fast_cast, fc_state=d.fc_state,
                    pup_auto=d.pup_auto, auto_waist=d.auto_waist,
                    **({"fc_calc": 1} if d.fc_state == "auto" else {}),
                    **({"dummy_songs": d.dummy_songs} if d.dummy_songs is not None else {}))

    def to_json(self):
        # 明示的な全解除は保存形式で区別する。空の曲リストだけでは作業ありにはしない。
        jobs = {job: self._job_to_dict(d) for job, d in self._jobs.items()
                if self.has_changes(job) or d.dummy_songs is not None}
        data = dict(version=2, job=self.job, include_weapons=self.include_weapons, jobs=jobs)
        return json.dumps(data, ensure_ascii=False, indent=1)

    def _warn(self, job, what, why):
        self.load_warnings.append("%s: %s (%s)" % (job, what, why))

    def _item(self, job, slot, raw, where):
        """作業のファイルの装備 1 つを読む。許可していない式などで読めなければ、警告に残して None。"""
        try:
            return EP.Item(slot, None, raw)
        except ValueError as ex:
            self._warn(job, "%s %s" % (where, slot), str(ex))
            return None

    def _dict_field(self, job, jd, key):
        v = jd.get(key, {})
        if isinstance(v, dict):
            return v
        self._warn(job, key, L("辞書でないので読みません", "not an object, skipped"))
        return {}

    def _load_job(self, job, jd, weapons_valid):
        """1 ジョブぶんの辞書を、そのジョブの内容として読み込む。中身の型・パス・装備の表記を確かめ、
        正しくないものは読まずに load_warnings に残す (生成する Lua に式を入れない・型の違いで止まらない)。"""
        if not isinstance(jd, dict):
            self._warn(job, L("ジョブの内容", "job data"), L("辞書でないので読みません", "not an object, skipped"))
            return
        bad_path = L("セットのパスの形が正しくありません", "invalid set path")
        entrust_conflict = L("インデ用の sets.midcast.Entrust と重複", "conflicts with sets.midcast.Entrust for Indi spells")
        keep = self.job
        self.job = job
        try:
            custom = []
            raw_custom = jd.get("custom", [])
            if not isinstance(raw_custom, list):
                self._warn(job, "custom", L("配列でないので読みません", "not a list, skipped"))
                raw_custom = []
            for x in raw_custom:
                if not isinstance(x, (list, tuple)) or len(x) < 2 or not isinstance(x[1], str):
                    self._warn(job, "custom", L("形の違う行 (%r) を読みません", "skipped a malformed row (%r)") % (x,))
                    continue
                path = valid_set_path(x[0])
                if path is None:
                    self._warn(job, "custom %r" % (x[0],), bad_path)
                    continue
                if self.is_entrust_key(path):
                    # 競合する追加欄だけを外す。装備はほかの未使用の割り当てと同様に保存する。
                    self._warn(job, "custom %s" % path, entrust_conflict)
                    continue
                alias = x[2] if len(x) >= 3 else None
                if alias is not None:
                    alias = valid_set_path(alias)
                    if alias is None:
                        self._warn(job, "custom alias %r" % (x[2],), bad_path)
                    elif self.is_entrust_key(alias):
                        self._warn(job, "custom alias %s" % alias, entrust_conflict)
                        alias = None
                custom.append((path, x[1], alias))
            self.custom = custom
            if job == "BRD" and "dummy_songs" in jd:
                self.set_dummy_songs(jd["dummy_songs"])
            if jd.get("lockstyle"):
                if isinstance(jd["lockstyle"], (int, str)) and not isinstance(jd["lockstyle"], bool):
                    self.set_lockstyle(jd["lockstyle"])
                else:
                    self._warn(job, "lockstyle", L("数でないので読みません", "not a number, skipped"))
            names = jd.get("received_manual", [])
            for name in names if isinstance(names, list) else []:
                if isinstance(name, str) and G._LUA_IDENT.fullmatch(name):
                    self.set_received_auto(name, False)
                else:
                    self._warn(job, "received_manual %r" % (name,), L("名前の形が正しくありません", "invalid name"))
            for p, b in self._dict_field(job, jd, "buffs").items():
                path = valid_set_path(p)
                ok = (path is not None and isinstance(b, list) and 3 <= len(b) <= 5
                      and not isinstance(b[0], bool) and isinstance(b[0], (int, str)) and str(b[0]).strip().isdigit()
                      and isinstance(b[1], str) and isinstance(b[2], str)
                      and not any(ord(ch) < 32 for ch in b[1] + b[2])
                      and (len(b) < 4 or b[3] in BUFF_PHASES) and (len(b) < 5 or b[4] in BUFF_KINDS))
                if not ok:
                    self._warn(job, "buffs %r" % (p,), L("形の違う行を読みません", "skipped a malformed row"))
                    continue
                self._cur().buffs[path] = (int(str(b[0]).strip()), b[1], b[2], b[3] if len(b) > 3 else "idle",
                                           b[4] if len(b) > 4 else "Magic")
            # FCの根拠を復元できたかだけを追う。着弾装備などの警告では補正を消さない。
            start = len(self.load_warnings)
            assignments = self._dict_field(job, jd, "assignments")
            fc_error = len(self.load_warnings) != start
            if not weapons_valid and "fc_state" in jd:
                self._warn(job, "include_weapons", L("武器出力の設定が不明です", "unknown weapon output setting"))
                fc_error = True
            for p, items in assignments.items():
                fc_path = p.startswith("sets.precast.FC")
                path = valid_set_path(p)
                if path is None:
                    self._warn(job, "assignments %r" % (p,), bad_path)
                    fc_error |= fc_path
                    continue
                if not isinstance(items, dict):
                    fc_error |= fc_path
                    self._warn(job, "assignments %s" % path, L("辞書でないので読みません", "not an object, skipped"))
                    continue
                start = len(self.load_warnings)
                slot_items = {}
                for slot, raw in items.items():
                    slot = EP.SLOT_ALIASES.get(slot, slot)
                    if slot not in EP.SLOTS:
                        self._warn(job, "assignments %s %r" % (path, slot), L("部位の名前が違います", "unknown slot"))
                        continue
                    it = self._item(job, slot, raw, path)
                    if it is not None:
                        slot_items[slot] = it
                if fc_path and len(self.load_warnings) != start:
                    fc_error = True
                if slot_items:
                    self.assignments[path] = slot_items
            start = len(self.load_warnings)
            for slot, raws in self._dict_field(job, jd, "weapons").items():
                if slot not in ("main", "sub", "range") or not isinstance(raws, list):
                    self._warn(job, "weapons %r" % (slot,), L("形の違う行を読みません", "skipped a malformed row"))
                    continue
                for raw in raws:
                    it = self._item(job, slot, raw, "weapons")
                    if it is not None:
                        self.add_weapon(slot, it)
            fc_error |= len(self.load_warnings) != start
            for key in ("three_stage", "pup_auto", "auto_waist"):
                v = jd.get(key, False)
                if not isinstance(v, bool):
                    self._warn(job, key, L("真偽値でないので、既定 (オフ) にします", "not true/false, using the default (off)"))
                    v = False
                setattr(self._cur(), key, v)
            start = len(self.load_warnings)
            roles = {r for r, _l in G.AMMO_ROLES}
            for role, raw in self._dict_field(job, jd, "ammo").items():
                if role not in roles:
                    self._warn(job, "ammo %r" % (role,), L("矢弾の役目の名前が違います", "unknown ammo role"))
                    continue
                it = self._item(job, "ammo", raw, "ammo")
                if it is not None:
                    self.set_ammo(role, it)
            for ws, raw in self._dict_field(job, jd, "ws_ammo").items():
                if any(ord(ch) < 32 for ch in ws):
                    self._warn(job, "ws_ammo %r" % (ws,), L("WS の名前の形が正しくありません", "invalid weapon skill name"))
                    continue
                it = self._item(job, "ammo", raw, "ws_ammo")
                if it is not None:
                    self.set_ws_ammo(ws, it)
            fc_error |= len(self.load_warnings) != start
            # 旧形式には入力元の記録がない。保存値は再確認まで参考値として残す。
            fc = jd.get("fast_cast", 0)
            state = jd.get("fc_state", "legacy" if fc else "pending")
            if "fc_state" in jd:
                for key in ("fast_cast", "assignments", "weapons", "ammo", "ws_ammo"):
                    if key not in jd:
                        self._warn(job, key, L("保存項目がありません", "missing saved field"))
                        fc_error = True
            if state == "auto" and not self.fc_items():
                self._warn(job, "sets.precast.FC", L("計算対象の装備がありません", "no gear for automatic calculation"))
                fc_error = True
            if state == "auto" and jd.get("fc_calc") != 1:
                state = "legacy"
            try:
                self.set_fast_cast(fc, state)
            except ValueError as ex:
                self._warn(job, "fast_cast", str(ex))
                fc_error = True
            if fc_error:
                self._warn(job, "fast_cast", L("FCを復元できません。再計算か手入力が必要です",
                                               "Cannot restore Fast Cast. Recalculate or enter the total"))
                self.set_fast_cast(0, "pending")
        finally:
            self.job = keep

    @classmethod
    def from_json(cls, text):
        """作業のファイルを読む。JSON でない・一番外側の形が違う・ジョブが FF11 のジョブの略称でないときは ValueError。
        中の項目の型の違いや、許可していない式を含む装備・パスは読まずに load_warnings に残す。"""
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(L("作業のファイルの形が違います (一番外側が辞書ではありません)。",
                               "This isn't a work file (the top level isn't an object)."))
        job = data.get("job", "SMN")
        if job not in C.ALL_JOBS:
            raise ValueError(L("ジョブ (%r) が FF11 のジョブの略称ではありません。", "The job (%r) isn't an FFXI job code.") % (job,))
        pr = cls(job)
        iw = data.get("include_weapons", False)
        if not isinstance(iw, bool):
            pr._warn(job, "include_weapons", L("真偽値でないので、既定 (オフ) にします", "not true/false, using the default (off)"))
            iw = False
        pr.include_weapons = iw
        weapons_valid = isinstance(data.get("include_weapons"), bool)
        try:
            if "jobs" in data:
                if not isinstance(data["jobs"], dict):
                    raise ValueError(L("作業のファイルの形が違います (jobs が辞書ではありません)。",
                                       "This isn't a work file (jobs isn't an object)."))
                for j, jd in data["jobs"].items():
                    if j not in C.ALL_JOBS:
                        pr._warn(j, L("ジョブ", "job"), L("FF11 のジョブの略称でないので読みません", "not an FFXI job code, skipped"))
                        continue
                    pr._load_job(j, jd, weapons_valid)
            else:
                # 古い形式 (1 つのジョブだけ): そのジョブの内容として読む
                pr._load_job(pr.job, data, weapons_valid)
        except (TypeError, AttributeError, KeyError, IndexError) as ex:
            # 確かめ漏れの型の違いでも、画面を止めずに「読めない作業」として知らせる
            raise ValueError(L("作業のファイルの中身の形が違います (%s)。", "The work file has an unexpected shape (%s).") % ex)
        return pr
