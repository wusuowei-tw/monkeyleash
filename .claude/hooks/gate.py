# -*- coding: utf-8 -*-
"""六站流程閘門 — 單一判定邏輯,兩層共用。

**「六站」是名字不是站數,站別以 `.agents/pipeline-stages.yaml` 為準**
(裁決 2026-09-07,票 94)。本檔的 R2 判定**從那個檔讀站名**,
不從這行字讀 —— 這一行是產品名,不是規格。

兩種呼叫模式(邏輯只有這一份):
  1. agent 前哨:`python gate.py`            讀 stdin 的 PreToolUse JSON,判單一檔案
     exit 0 放行 / exit 2 擋下(stderr 回饋給 AI)
  2. 權威判定:`python gate.py --pre-commit`  讀 git staged 檔案,逐一判定
     exit 0 放行 / exit 1 擋下 commit(綁得住所有人,含非 Claude 的 agent 與人工 commit)

三條硬擋:
  R1  docs/specs/** 內容含程式碼(``` 圍籬 / def / import / function)
  R2  pipeline.json 的 stage != implement 時寫入原始碼目錄
  R3  寫原始碼但對應 tests/test_<name>.py 不存在(防先寫碼再補測試)
"""

import ast
import datetime
import hashlib
import io
import json
import os
import posixpath
import re
import stat
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PIPELINE = os.path.join(ROOT, ".dev", "pipeline.json")          # 狀態(被寫)
# 站別定義檔:**相對路徑是單一來源**(票 133 批二 #8/#9,裁決 2026-09-22 採 B3)。
# 理由與 `FRICTION_LOG_REL` / `LEGACY_LIST_REL` / `CANON_CODE_REVIEW_REL` 逐字相同 ——
# 提交時點要把相對路徑交給 `git show :<path>`,而從一個 import 時凍結的絕對路徑
# 反算回來是錯的(`rel()` 用的是**當下的** `ROOT`,測試只 patch 其中一個就會吐出
# `../../..` 逃逸路徑,而 `git show :../../..` 毫無意義)。
# **讓相對的那一份當來源**,絕對路徑由它 + `ROOT` 長出來 —— 同 `LEGACY_LIST` 的樣板。
STAGES_DEF_REL = ".agents/pipeline-stages.yaml"
STAGES_DEF = os.path.join(ROOT, *STAGES_DEF_REL.split("/"))  # 定義(唯讀)
# code-review 正典:**相對路徑是單一來源**(票 133 批一 ⑥)。
# 理由與 `FRICTION_LOG_REL` / `LEGACY_LIST_REL` 逐字相同 —— 要交給
# `git show :<path>` 的相對路徑不得從絕對路徑反算:`rel()` 用的是**當下的** `ROOT`,
# 而本常數是 **import 時**凍結的,測試只 patch 其中一個就會吐出 `../../..` 逃逸路徑。
# ⚠ **與 `TO_SPEC_CANON_REL` 的差別**:to-spec 的路徑原本就在函式內用字面組,
# 那裡是「把字面抽成常數」;**這裡是真的要解那個反算問題**。
CANON_CODE_REVIEW_REL = ".agents/skills/code-review/SKILL.md"
CANON_CODE_REVIEW = os.path.join(ROOT, *CANON_CODE_REVIEW_REL.split("/"))

# 原本是 SRC_DIRS 白名單 —— 那是 fail-open:任何**新**模組都不在名單上,
# 一律放行。spec 要求「新增一個獨立模組」時整站無防護。改為黑名單:
# 除了下列非原始碼位置,其餘副檔名符合的一律視為原始碼。新模組預設被守。
# 狀態檔分類。判準是**這個檔案壞掉或消失時,正確行為是什麼**:
#   證據(消失即失去判定依據 → fail-closed)  放 .dev/
#   快取(可重建的純加速結構 → 重算)         放 .cache/,不進版控
# 目錄本身就是分類,不必靠記性維持;新增狀態檔時看它該擺哪就知道它是哪一類。
#
# ## F-036 修訂(票 31,2026-08-14)
#
# **舊文**:上面第一行原本寫「放 .dev/,**進版控**」,而 `.gitignore` 忽略
# 整個 `/.dev/` —— 三處說法不一致(本檔、`redlight.py`、`.gitignore`),
# 實測 `git ls-files .dev` = 0。**註解描述了一個不存在的機制。**
#
# **現行分軌**,判準是「可審計性 vs 流量」,而兩邊各有一條存續管道:
#   gate-exemptions.jsonl / provenance.jsonl  **進版控** —— 豁免史要可逐筆對帳
#                                             (票 24:不進版控的帳本對不了帳)
#   test-runs.jsonl                           **不進版控** —— 每跑一次測試就長,
#                                             存續歸 R5 的週級異地備份
#   pipeline.json                             不進版控 —— 執行期狀態,每台機器不同
#
# **「證據要進版控」不再是一句無條件的話。** 判準沒變(消失即失去判定依據),
# 變的是「怎麼讓它不消失」不只有版控一條路。
EXEMPTION_LOG = os.path.join(ROOT, ".dev", "gate-exemptions.jsonl")   # 證據
RUN_LOG = os.path.join(ROOT, ".dev", "test-runs.jsonl")               # 證據

# ── 凍結清單的位置:**相對路徑是單一來源**,絕對路徑由它長出來 ──────────────
#
# 理由與 `FRICTION_LOG_REL` 逐字相同(票 133 批一 ①):R6 改讀 index 之後需要一個
# **repo 根相對**的路徑交給 `git show :<path>`,而從 `LEGACY_LIST` 這個
# **import 時凍結的絕對路徑**反算回來是錯的 —— `rel()` 用的是**當下的** `ROOT`,
# 測試 `monkeypatch.setattr(gate, "ROOT", tmp)` 只換其中一個時會吐出
# `../../../..` 的逃逸路徑,而 `git show :../../..` 毫無意義。
#
# **判準**:要交給 git 的相對路徑,不得從一個絕對路徑「反算」回來 ——
# 反算的結果取決於兩個可以各自漂移的東西。**讓相對的那一份當來源。**
LEGACY_LIST_REL = ".agents/legacy-no-redlight.txt"
LEGACY_LIST = os.path.join(ROOT, *LEGACY_LIST_REL.split("/"))  # 凍結定義,只減不增


def _legacy_list_lines(path=None, cwd=None):
    """凍結清單的**行**。回 `(lines, why)`;`why` 非 None 表示讀不到。

    ## 來源綁**執行上下文**,不綁函式(票 133 批一 ④)

      `path` 給了   -> 讀**那個檔**(工作樹)。`check()` 裡 R3 的兩個豁免查詢、
                      以及明確指定一個檔的測試入口走這條。**行為一個字沒動。**
      `path` 沒給   -> 讀**這個 repo 要提交的那一份**(index),`cwd` 供測試指定 repo。

    **預設是 index,不是工作樹** —— 預設值就是「新東西」會拿到的東西,
    而閘門的紀律是**新東西預設被守**(CLAUDE.md 的黑名單 / fail-closed 那一條)。

    ⚠ **兩個讀取點共用本函式,而那是刻意的**:`read_go_live()` 取第一行的 sha、
    `legacy_no_redlight()` 取其餘行的路徑 —— **它們是同一份資料的兩半**。
    分開各讀一次的話,只換一支就會得到「A 版的 sha × B 版的條目」,
    而那個組合**在任何真實版本裡都不存在**:它是誰都沒寫過的第三種清單,
    會被 fail-closed 報成「清單有問題」,把人推去刪一份本來正確的清單(票 55)。
    **共用一次讀取,那個狀態就構造不出來。**

    **必須解包。** 回的是 tuple,而 `(None, "…")` 在 `if` 裡**是真的**(票 13 C)。
    """
    if path is not None:
        try:
            return io.open(path, encoding="utf-8").read().splitlines(), None
        except Exception as e:
            return None, "讀不到 %s(%s)" % (rel(path), e)
    text, why = staged_text(LEGACY_LIST_REL, cwd=cwd)
    if why is not None:
        return None, why
    return text.splitlines(), None


def _go_live_from_lines(lines):
    """從清單的行取 go-live sha。取不到回 None。"""
    for line in lines:
        if line.startswith("# go-live:"):
            return line.split(":", 1)[1].strip() or None
    return None


def _entries_from_lines(lines):
    """從清單的行取路徑集合(去註解、去空行)。"""
    out = set()
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line.replace("\\", "/"))
    return out


# ── 排水紀錄(票 137 / C 最小版)────────────────────────────────────────────
#
# 格式的權威定義在票 137 票面。這裡只放解析所需的三個常數。
_DRAIN_MARKER = "drained:"
_DRAIN_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DRAIN_TICKET_RE = re.compile(r"^[A-Za-z0-9-]+$")


def drained_from_lines(lines):
    """從清單的行取**排水紀錄**。回 `(drained, malformed)`。

        # drained: <path> <YYYY-MM-DD> <ticket>

    ## ⚠ 消費端限制:**只有測試能用它**

    **R3 / R6 / #10 任何判定都不得呼叫本函式。** 讀了就等於讓「清單以外的一行字」
    也能影響豁免,而那正是 R6 存在的理由(ADR 0006:「被 R3 擋下的人只要在清單
    末尾加一行就豁免到手」)。排水紀錄回答的是**「這一筆為什麼不在清單上」**,
    不是**「這一筆能不能豁免」** —— 後者的答案永遠只從 `_entries_from_lines()` 來。

    ## 為什麼是註解行

    行首 `#` 是**構造保證**,不是紀律:`_entries_from_lines()` 對每一行做
    `line.split("#", 1)[0]`,所以排水紀錄**無論寫什麼都不可能變成清單條目**。
    「排水紀錄別被讀成豁免」這件事因此不需要任何人記得 —— 它做不到。

    ## 格式錯誤的處置:**不生效,且出聲**

    認得出是排水條目(以 `drained:` 起頭)但欄位不合格 ⇒ 進 `malformed`,
    **不計入 `drained`**。

      - **不計入**的方向是 fail-closed:少算一筆排水 ⇒ 完整性判定的
        `expected - entries - drained` 非空 ⇒ **轉紅**,不會誤放行。
      - **出聲**是因為**一個打錯字的控制行若靜默地不生效,它看起來與生效一模一樣**。

    不以 `drained:` 起頭的註解 = 一般散文,**忽略,且不算格式錯誤** ——
    舊的散文排水紀錄因此原地保留不刪(F-036),新舊並存。

    ## 只解析傳入的 `lines`

    **不自行開檔。** 呼叫端負責讀,而且該和 `_go_live_from_lines()` /
    `_entries_from_lines()` **共用同一次讀取** —— 分開各讀一次會混出
    「A 版的 sha × B 版的條目 × C 版的排水紀錄」,那份清單誰都沒寫過(票 55)。
    """
    drained = set()
    malformed = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith("#"):
            continue                                  # 條目或空行,不歸本函式管
        body = stripped[1:].strip()
        if not body.startswith(_DRAIN_MARKER):
            continue                                  # 一般散文:忽略,不算錯
        fields = body[len(_DRAIN_MARKER):].split()
        if len(fields) != 3:
            malformed.append(line)
            continue
        path, date, ticket = fields
        if not _DRAIN_DATE_RE.match(date) or not _DRAIN_TICKET_RE.match(ticket):
            malformed.append(line)
            continue
        drained.add(path.replace("\\", "/"))           # 與 _entries_from_lines 同一種正規化
    return drained, malformed


def read_go_live(path=None, cwd=None):
    """紅燈紀錄機制上線的 commit —— 清單的入場券就是「在這個 commit 的樹裡」。
    不用日期(可改),用樹(要改寫歷史才動得了)。

    **從清單檔本身讀,不寫死在這裡。** gate.py 是要被照抄到新專案的框架檔,
    而 sha 綁死產生它的那個 repo:寫死的話照抄過去會拿一個在目標 repo
    不存在的 commit 去驗每一筆,安裝的強制驗證當場失敗。
    sha 與它定義的清單是同一件事,住在同一個檔案裡。

    `path` / `cwd` 的語意見 `_legacy_list_lines`:**沒給讀 index,給了讀工作樹。**
    """
    lines, why = _legacy_list_lines(path, cwd)
    if why is not None:
        return None
    return _go_live_from_lines(lines)


MOUNT_CACHE = os.path.join(ROOT, ".cache", "mount-check.json")        # 快取

# 閘門自身 —— R2 豁免、R3 照常適用。名單是**具體檔案**,不是「.claude 底下的 .py」
# 這種籠統類別:後者又是白名單思維的變形。理由見 docs/adr/0004。
GATE_SELF = (".claude/hooks/gate.py",)

# 規則的分時點語意差異 —— **宣告寫在規則自己的定義裡**,不在測試裡維護豁免清單
# (那會退化成裝飾)。要新增一條分歧就得動這裡並寫 ADR,是看得見的動作。
# 未宣告卻出現「權威比前哨鬆」= 缺陷,由不變式測試擋下。
RULE_DIVERGENCE = {
    "R2": {
        "adr": "docs/adr/0005-r2-time-point-semantics.md",
        "why": "寫入時問『現在這一站可以寫原始碼嗎』;提交時問『你是不是還停在前置站』。"
               "實作完成後站別本來就會往 review / idle 走,拿寫入時的問題去問提交會擋掉每一次合法提交。"
               "**票 10 再加一格**:提交時另有內容豁免 —— staged 的位元組與上游 provenance "
               "釘住的物件逐位元組相同時放行(docs/adr/F-0016-r2-content-bound-exemption.md)。"
               "那一格前哨沒有,因為它判的是 index,而前哨手上只有編輯後的內容;"
               "同步工具也不經前哨(sync.py 直接寫檔,不走檔案工具)。",
    },
    "R3": {
        "adr": "docs/adr/F-0013-r3-redlight-judges-the-implementation.md",
        "why": "紅燈的**票號歸屬**只在前哨問得出來 —— 提交時 ticket_id 已清空"
               "(一輪做完站別會往前走),拿寫入時的問題去問提交會擋掉每一次合法提交。"
               "實質保證不變:兩個時點都要求『紅燈發生在這次改動之前』(HEAD 雜湊那一半),"
               "提交時少的只是『屬於哪一張票』這個歸屬,不是紅燈本身。",
    },
    "R7": {
        "adr": "docs/adr/0008-r7-is-sentinel-only.md",
        "why": "R7 管的是**工具呼叫**,而 commit 只看得到 staged 檔案內容 —— "
               "『這個檔案是用 Bash 還是 Write 寫的』在提交時已經不存在了。"
               "因此 R7 只活在前哨,繞過前哨就沒有第二道。這是規則對象的性質,不是放水。",
    },
    "R11": {
        "adr": "docs/adr/F-0017-r11-stage-card-is-sentinel-only.md",
        "why": "R11 管的是 **AI 檔案工具的寫入** —— 提交時只看得到 staged 內容,"
               "分不出站牌是誰改的,而站牌的合法修改者是使用者本人。"
               "因此 R11 只活在前哨,繞過前哨就沒有第二道。這是規則對象的性質,不是放水。",
    },
}

# ─────────────────────────────────────────────────────────────────────────────
# 降級組(刪規則輪,Jeff 2026-11-01 裁決):流程規則從「擋」降為「提示」。
#
# **依呼叫位置降級,不依訊息文字判代號。** 降級位置只有:
#   `check()` 的兩個出口(前哨 `mode_hook`、提交逐檔 `mode_pre_commit`)
#   提交時 R5 兩支(`check_third_axis_mount` / `check_to_spec_override`)、R6、R9 的呼叫位置
# 其他結果一律照原樣擋(R4、R7、R10、R11、上游影子、各 fail-closed)。
#
# `check()` 只住 R1/R2/R3/R8 —— 它遇到第一筆就 return,所以**四條成組**:
# 名單裡四條全在才降,部分在 ⇒ 照擋。結構測試釘住「`check()` 只含這四個代號」,
# 日後要在 `check()` 裡加硬擋規則,得先把它搬出來,否則會被排在前面的降級規則吞掉。
#
# 降級提示**不進影子日誌**(裁決 b);豁免帳本記判定訊息的第一行、本機路徑先拿掉(裁決 a,
# 見 `advisory_note`)。恢復:把代號從名單拿掉(`check()` 那組四條一起拿)。
# ─────────────────────────────────────────────────────────────────────────────
CHECK_RULES = frozenset({"R1", "R2", "R3", "R8"})
ADVISORY_RULES = frozenset({"R1", "R2", "R3", "R8", "R5", "R6", "R9"})
ADVISORY_HEAD = "[六站閘門/指引]"


def _check_is_advisory():
    """`check()` 出口降級與否。四條全在名單才算;部分在 ⇒ False(往擋倒)。"""
    return CHECK_RULES <= ADVISORY_RULES


def _advisory_text(msgs):
    """降級提示的輸出。**標頭與擋下訊息分得開**,讓人一眼看出這幾則沒有擋。"""
    return ("%s 以下是流程規則的判定 —— 已降為工作指引,本次不擋:\n%s"
            % (ADVISORY_HEAD, "".join("  %s\n" % m for m in msgs)))


# 拿掉 repo 根與家目錄之後,還長得像本機絕對路徑的形狀 ⇒ 整句不存。
_ABS_PATH_SHAPE = re.compile(r"[A-Za-z]:[\\/]|(?<![\w.<>-])/(?:home|Users|root|tmp|var|mnt|cygdrive)/")


def advisory_note(msg):
    """豁免帳本 `advisory` 欄:判定訊息的**第一行**,本機路徑先拿掉(裁決 a)。

    第一行之後常帶實際查找位置(絕對路徑,例如 R2 讀不到站牌那一則),所以只取第一行 ——
    與 `log_shadow` 只記第一行是同一條限制。第一行裡的 repo 根與家目錄換成 `<repo>` / `<home>`;
    換完仍有絕對路徑形狀(例如例外訊息夾帶的別處路徑)⇒ 不存原文,只留代號與一句說明。
    """
    lines = (msg or "").splitlines()
    first = lines[0] if lines else ""
    for real, mark in ((ROOT, "<repo>"), (os.path.expanduser("~"), "<home>")):
        if real and real not in ("/", "\\"):
            for form in (real, real.replace("\\", "/")):
                first = first.replace(form, mark)
    if _ABS_PATH_SHAPE.search(first):
        m = re.match(r"\[[^\]]*\]", first)
        return "%s(判定訊息含本機路徑形狀,原文未存)" % (m.group(0) if m else "")
    return first

# ─────────────────────────────────────────────────────────────────────────────
# 三份非原始碼清單。**判準只有一句:會不會被執行,或被建置工具當成邏輯消費。**
#
# 每一項都要寫理由,而且理由要用同一句判準表述 —— 清單一長,判準就會漂移,
# 理由欄是讓漂移看得見的東西。沒有它,一年後有人往裡面加 entrypoint.sh,
# 沒有東西攔得住。
#
# 三份互斥:同一個項目不得落在兩份裡,否則行為取決於檢查順序,那是隱形的。
#
# ⚠ `redlight._SEARCH_SKIP` 看起來像本清單的副本,**兩份刻意不同,合併會 fail-open**
# (票 114 B-3 實測:併進來會讓 `.scratch/` 底下的碼脫離站別限制,而 R7 的官方出口
# 就指向那裡;`PROTOTYPE_RE` 同時靜默變死碼)。差集由
# `tests/test_non_source_list_parity.py` 釘住 —— **對的是差集,不是相等。**
# ─────────────────────────────────────────────────────────────────────────────

NON_SOURCE_DIRS = {
    ".dev": "流程狀態與證據,不被執行",
    ".agents": "skill 定義與站別定義,由 agent 讀取為指令文字,不被執行",
    "skills": "同 .agents,鏡像目錄",
    "docs": "文件,不被執行",
    "tests": "測試自身,受測試執行器消費但不是產品原始碼(R3 的對象是被測物)",
    "logs": "執行輸出,不被執行",
    "assets": "靜態資產,不被執行",
    "build": "建置產出物,不是來源",
    "scripts": "維運腳本,不進產品線;變更由人直接驗證",
    ".venv": "第三方套件,不是本 repo 的來源",
    ".venv-gates": "閘門專用 venv(票 156):第三方套件與直譯器,不是本 repo 的來源",
    "node_modules": "第三方套件,不是本 repo 的來源",
    ".git": "版控內部資料,不被執行",
    "__pycache__": "位元碼快取,由來源產生",
    "tradingagents.egg-info": "封裝中繼資料,由來源產生",
}
# prototype 依定義是丟棄式的,不進產品線,不受站別限制(見 docs/adr/0002)
PROTOTYPE_RE = re.compile(r"^\.scratch/[^/]+/prototype/")

# 原本是 CODE_EXT 白名單(只有 9 種副檔名算原始碼)—— 與 SRC_DIRS 同一個病:
# 任何**新型態**的檔案(Dockerfile、Makefile、無副檔名腳本、還沒用過的工具的組態)
# 都不在名單上,一律放行。目錄那層已反轉(見 docs/adr/0003),這是最後一處。
#
# 反轉後:原始碼目錄底下一切皆視為原始碼,除非副檔名在下列清單內。
# 誤擋的方向可枚舉且穩定(文件、資料、鎖定檔),漏守的方向是開放的。
# 被誤擋的檔案,正確處置是把副檔名加進這裡 —— 看得見的決定,不是沉默的洞。
NON_SOURCE_EXT = {
    ".md": "文件,不被執行", ".rst": "文件,不被執行",
    ".txt": "文件,不被執行", ".adoc": "文件,不被執行",
    ".csv": "資料,不被執行", ".tsv": "資料,不被執行",
    ".json": "設定值或資料,被讀取但不含可執行邏輯",
    ".yaml": "設定值或資料,被讀取但不含可執行邏輯",
    ".yml": "設定值或資料,被讀取但不含可執行邏輯",
    ".toml": "設定值,被讀取但不含可執行邏輯",
    ".ini": "設定值,被讀取但不含可執行邏輯",
    ".cfg": "設定值,被讀取但不含可執行邏輯",
    ".xml": "資料,被讀取但不含可執行邏輯",
    ".properties": "設定值,被讀取但不含可執行邏輯",
    ".lock": "相依鎖定檔,由套件管理器產生",
    ".log": "執行輸出,不被執行",
    ".pyc": "位元碼,由來源產生", ".pyo": "位元碼,由來源產生",
    ".png": "資產,不被執行", ".jpg": "資產,不被執行",
    ".jpeg": "資產,不被執行", ".gif": "資產,不被執行",
    ".svg": "資產,不被執行", ".ico": "資產,不被執行",
    ".pdf": "資產,不被執行", ".zip": "封存,不被執行", ".gz": "封存,不被執行",
    ".xlsx": "試算表報表,資料,不被執行(儀表板產物,日常資料流)",
    ".xls": "試算表報表,資料,不被執行", ".ods": "試算表報表,資料,不被執行",
    ".parquet": "資料,不被執行", ".duckdb": "資料庫檔,不被執行",
    ".db": "資料庫檔,不被執行", ".sqlite": "資料庫檔,不被執行",
    ".example": "樣板,不被執行也不被建置消費",
    ".sample": "樣板,不被執行也不被建置消費",
    ".template": "樣板,不被執行也不被建置消費",
}

# 無副檔名、或副檔名分不出性質的具體檔名。這是第三個面向:
# 「無副檔名的檔案一律視為原始碼」會讓 Makefile 與 LICENSE 落在同一類 ——
# 前者會被建置工具消費、後者不會,單靠副檔名分不開,所以誠實開第三份。
NON_SOURCE_NAMES = {
    "LICENSE": "純文字授權書,不被執行也不被建置消費",
    "NOTICE": "純文字聲明,不被執行也不被建置消費",
    "AUTHORS": "純文字名單,不被執行也不被建置消費",
    ".gitignore": "版控忽略規則,只含路徑樣式,無可執行邏輯",
    ".dockerignore": "建置忽略規則,只含路徑樣式,無可執行邏輯",
    ".env": "環境變數值,被行程讀取但不含可執行邏輯",
}

CODE_IN_SPEC_RE = re.compile(r"```|^\s*(def|class|import|from|function|const|let)\s", re.M)


def exemption_hint(rel_path=None):
    """指出**該改的那一份**清單與該加的項目。

    三份全印出來的話,人得自己判斷該改哪一份 —— 那正好是這個訊息要省掉的認知成本。
    有副檔名就指副檔名清單,沒有就指檔名清單;判斷不出來才退回全印。
    """
    me = os.path.relpath(os.path.abspath(__file__), ROOT).replace("\\", "/")
    lines = {"NON_SOURCE_DIRS": "?", "NON_SOURCE_EXT": "?", "NON_SOURCE_NAMES": "?"}
    try:
        for i, line in enumerate(io.open(os.path.abspath(__file__), encoding="utf-8"), 1):
            for name in lines:
                if line.startswith(name) and lines[name] == "?":
                    lines[name] = i
    except Exception:
        pass

    if rel_path:
        base = os.path.basename(rel_path)
        ext = os.path.splitext(base)[1]
        if ext:
            return ("%s:%s 的 NON_SOURCE_EXT 加一筆 %r(附理由:為什麼它不會被執行"
                    "或被建置消費)" % (me, lines["NON_SOURCE_EXT"], ext))
        return ("%s:%s 的 NON_SOURCE_NAMES 加一筆 %r(附理由:為什麼它不會被執行"
                "或被建置消費)" % (me, lines["NON_SOURCE_NAMES"], base))

    return " / ".join("%s:%s 的 %s" % (me, lines[n], n) for n in lines)


def authoritative_layer(root=None):
    """權威層裝了沒。回傳 (installed, detail)。

    `.git/hooks/` 依 git 設計不進版控 —— clone 出來的副本上這一層不存在,
    而且**完全靜默**:前哨照跑、測試照綠,沒有東西會說它不在。
    F-009 的最終形式:規則存在,但整層沒被部署。

    判定看的是**內容**不是檔案存不存在:專案本來就可能有自己的 pre-commit,
    只驗檔案在不在的話,別人的 hook 佔著位子就會被判成已安裝。

    **這個偵測自己有涵蓋不到的地方,見 not_installed_notice()。**
    零接觸安裝不可能:git 刻意不讓 clone 自動執行任何東西。
    """
    r = root or ROOT
    hooks_dir = os.path.join(r, ".git", "hooks")
    try:
        p = subprocess.run(["git", "config", "--get", "core.hooksPath"],
                           cwd=r, capture_output=True)
        configured = p.stdout.decode("utf-8", "replace").strip()
        if p.returncode == 0 and configured:
            hooks_dir = configured if os.path.isabs(configured) else os.path.join(r, configured)
    except Exception:
        pass  # 讀不到就用預設位置查;查不到會判成沒裝 —— 吵鬧的方向

    hook = os.path.join(hooks_dir, "pre-commit")
    if not os.path.exists(hook):
        return False, "找不到 pre-commit(查過 %s)" % rel(hook)
    try:
        body = io.open(hook, encoding="utf-8", errors="replace").read()
    except Exception as e:
        return False, "pre-commit 讀不到(%s):%s" % (rel(hook), e)
    if "gate.py" not in body:
        return False, ("%s 存在,但它不呼叫 gate.py —— 那是別人的 hook 佔著位子,"
                       "不是本框架的權威層。" % rel(hook))
    # **模式旗標也要在。** 只比對 "gate.py" 的話,一支
    # `exec python .../gate.py`(沒帶 --pre-commit)會被判成已安裝 ——
    # 而它跑的是 gate.py 的預設模式,**什麼都不擋**。
    # 檔案在、名字對、內容含 "gate.py",三件事都成立而那一層仍然不存在:
    # 這是「讀起來在守、實際只守一部分」的形狀(R4 那一族),
    # 判定用的證據比它宣稱保證的東西弱一階(票 27)。
    if "--pre-commit" not in body:
        return False, ("%s 有呼叫 gate.py,但**沒帶 `--pre-commit`** —— "
                       "那跑的是預設模式,不是權威判定,什麼都不會擋。" % rel(hook))
    # **洩漏段也要在**(票 76 B5)。hook 的契約是兩段都接(.githooks/pre-commit,
    # 票 27),而本判定原本只找 "gate.py" 與 "--pre-commit" —— 判定用的證據比
    # 契約弱一階(與上面 --pre-commit 那格同族,方向相反:那次掉的是 gate 段,
    # 這格掉的是 leak_scan 段)。少了這格,裝好之後洩漏段被降級是**完全靜默**的:
    # 常駐提醒照說已安裝、活體金絲雀照綠,唯一驗它的時點是安裝當下
    # (verify_gates 的 F-062 檢查),而那個時點只有一次。
    if "leak_scan" not in body:
        return False, ("%s 有六站那段(gate.py --pre-commit),但**沒接 leak_scan** "
                       "—— 洩漏偵測層不在:含真金鑰的 commit 會直接成功"
                       "(F-062 負控實測過的方向)。兩段都接才算裝好。" % rel(hook))
    return True, "%s 已接 leak_scan + gate.py --pre-commit(兩段)" % rel(hook)


def not_installed_notice(detail):
    """沒裝時要說的話 —— 含**它自己涵蓋不到什麼**。

    只說「沒裝,請裝」讀起來像裝了就全部關上了。實際上:
      前哨(隨 .claude/settings.json 走)只涵蓋 AI 路徑;
      測試(隨 tests/ 走)涵蓋所有人,但沒有機制強制它被跑(F-025)。
    兩者都碰不到「clone 下來直接手動 commit 的人」。那個缺口關不掉,明寫(docs/adr 票 05)。
    """
    return ("[權威層未安裝] %s\n"
            "     裝法:把 .git/hooks/pre-commit 指向 gate.py --pre-commit,\n"
            "     或 git config core.hooksPath <進版控的 hook 目錄>。\n"
            "     注意:本偵測只在 AI 走前哨、或有人跑測試時會出聲 ——\n"
            "     **clone 下來直接手動 commit 的人碰不到它**,那個缺口關不掉。" % detail)


def sentinel_footer():
    """前哨擋下訊息的結尾。

    原本無條件寫「權威判定在 pre-commit,繞過前哨仍會在 commit 被擋」——
    權威層不在時那是假的,而且是最糟的一種假:它讓人以為還有第二道。
    """
    installed, detail = authoritative_layer()
    if installed:
        return "(權威判定在 pre-commit,繞過前哨仍會在 commit 被擋)"
    return not_installed_notice(detail)


# ─────────────────────────────────────────────────────────────────────────────
# R7 —— Bash 寫入 repo 一律擋。**收口,不是擴涵蓋。**
#
# 不做「解析寫入目標」:heredoc 內文的路徑、sed -i、> 重導、tee、自己算路徑的腳本
# —— 解不完,而 **60% 有效的解析器比零涵蓋更危險**:零涵蓋你知道它是零,
# 60% 你會以為 Bash 被守住了。那是 R4 的形狀(讀起來在守,實際只守一部分,
# 而沒有東西告訴你是哪一部分)。
#
# 述詞只回答「有沒有在寫」,不回答「寫到哪」。判斷不出來就當作在寫。
# 所有寫入被逼回 Write/Edit,而那條路 R1–R6 已經守得住且驗過兩個環境。
#
# **殘留缺口(明寫)**:`python foo.py` 這種指令本身看不出在寫的仍然穿得過去。
# 不假裝擋得住 —— 那正是拒絕解析器的同一個理由。
#
# ## 兩條設計原則(票 21 落地時寫下,不只留在票裡)
#
# **一、偵測要過度涵蓋,抽取才要誠實。**
# `WRITE_CONSTRUCT`(判斷有沒有在寫)刻意跑在**原字串**上,連引號裡的都算 ——
# 因為引號內容可能被執行(`sh -c "rm -rf x"`),而那從字串本身判斷不出來。
# 目標抽取則相反:遮掉引號內部、抽不到就說抽不到。
# **把遮蔽用到偵測上,就是把誤擋換成漏擋 —— 誤擋會被抱怨,漏擋不會有人發現。**
#
# **二、答案不在字串裡的東西,再多解析也拿不到。**
# 跳脫空白(那個空白是分隔符還是檔名的一部分)、變數的值、執行期的 cwd、
# 引號內容會不會被執行 —— 這些都不是字串的性質。
# 對它們的正確姿態是 **refuse 並明說**,不是猜一個看起來像路徑的東西:
# **擋得住而說不出來,好過擋得住而說錯**(具體而錯誤的訊息會被相信)。
# ─────────────────────────────────────────────────────────────────────────────

# 會動到檔案的指令 —— **單一來源**,偵測(正則)與抽取(集合)都從這裡長出來。
#
# 票 29 之前是兩份各自維護的名單,而 `WRITE_COMMANDS` 的註解宣稱
# 「與 WRITE_CONSTRUCT 的第一段同一份名單」—— 實測兩者的 PowerShell 交集是
# **空集合**。註解描述了一個從未存在的同步,後果是那五個 cmdlet
# 偵測得到卻抽不出目標,訊息退化成「(解析不出寫入目標)」。
# 兩份會分岔,所以現在只有一份(ADR 0003 的同一句話)。
POSIX_WRITE_COMMANDS = ("tee", "cp", "mv", "touch", "mkdir", "install",
                        "rm", "rmdir", "dd", "truncate")

# PowerShell 的動詞-名詞。**寫入與刪改是同一個家族,要一起收。**
# 票 29 之前只收了寫入那半,於是**專案內 `Remove-Item` 同時穿過 R7 與 G1**
#(G1 第二級刻意只管專案外,那是寫在 g1_guard.py 註解裡的設計)。
# 漏掉刪除的方向特別差:寫入被漏還留著檔案可以事後看,刪除被漏之後沒有東西可以看。
#
# **列舉來源是 PowerShell 的動詞表,不是「我想得到的」**(F-083):
# 想不到不等於不存在,所以往後要加的時候去查動詞表,不要憑印象。
PS_WRITE_CMDLETS = (
    # *-Content
    "Set-Content", "Add-Content", "Clear-Content", "Out-File",
    # *-Item(檔案本體的增刪搬改)
    "New-Item", "Remove-Item", "Move-Item", "Copy-Item", "Rename-Item",
    "Set-Item", "Clear-Item",
    # Export-*:把資料直接寫成檔
    "Export-Csv", "Export-Clixml", "Export-Alias",
    # 壓縮/解壓 —— **解壓也是寫**
    "Compress-Archive", "Expand-Archive",
    # 其餘寫檔者(第三類調查的產出)
    "New-FileCatalog", "Update-ScriptFileInfo", "Tee-Object",
    "Start-Transcript", "Save-Help", "Trace-Command", "Set-TraceSource",
)

WRITE_CONSTRUCT = re.compile(
    r"(?:^|[\s;&|(])(?:" + "|".join(POSIX_WRITE_COMMANDS + PS_WRITE_CMDLETS) + r")(?:\s|$)"
    r"|(?<![0-9])>>?(?!&)"          # > 與 >>,但排除 2>&1 這種 fd 重導
    r"|<<"                          # heredoc
    r"|sed\s+(?:-[a-zA-Z]*\s+)*-i", re.IGNORECASE)

# PowerShell 具名參數裡**會是路徑**的那幾個。可列舉,所以列舉。
# 其餘參數的值一律不當目標 —— `-Value hello` 的 `hello` 不是路徑,
# 把它當目標就是票 21 那個「具體而錯誤」的訊息,而人會相信它然後去找一個不存在的路徑。
#
# **參數名的歧義被動詞閘中和掉了。** `-FilePath` 在 `Tee-Object` 是輸出、
# 在 `Start-Job` 是**輸入腳本** —— 同一個名字,相反方向。
# 純參數比對會把後者誤判成寫入;而這份清單只在「動詞已經是已知寫入者」時才被查,
# 所以 `Start-Job` 根本走不到這裡。**歧義由上一層解決,不是由這一層猜。**
PS_PATH_PARAMS = {"-path", "-literalpath", "-destination", "-newname", "-target",
                  "-destinationpath", "-catalogfilepath", "-filepath", "-outfile"}

BASH_ALLOWED_CMDS = {
    "git": "版控自己的寫入(索引、工作區、.git),逼它走檔案工具沒有意義",
    "python -m pytest": "測試執行器產生 .dev/ 證據與 __pycache__,那是它的職責",
    "pytest": "同上",
    "pip": "套件管理器寫 .venv,不是本 repo 的來源",
    "python -m pip": "同上",
    "npx": "上游 skills 工具,唯一入口是 scripts/skills-update.sh",
    "bash scripts/skills-update.sh": "skills 更新的唯一入口,它自己會跑全規則驗證",
    "python .claude/": "閘門與可攜化工具自身(gate/redlight/install/verify_gates)",
}

BASH_ALLOWED_TARGETS = {
    "/dev/null": "丟棄輸出,不產生檔案 —— 只在解析後落在 repo 之外時適用",
    "/tmp/": "系統暫存 —— 只在解析後落在 repo 之外時適用",
    "scratchpad": "工作階段暫存目錄 —— 只在解析後落在 repo 之外時適用",
    ".dev/": "流程證據,由機制自己追加(append-only),不是人在編輯",
    "__pycache__": "位元碼,由直譯器產生",
    ".cache/": "快取,可重算",
    "build/": "建置產出物,不是來源",
}

# 上表哪幾項是**「在 repo 之外」才成立**的許可(票 111)。
#
# 原本這件事只寫在理由欄的措辭裡(「在 repo 之外」),而比對**完全不驗它** ——
# 只問「路徑成分裡有沒有這個名字」,於是 repo 內的 `tmp/` 與 `scratchpad/`
# 一起被當成系統暫存,`rm -rf tmp/` 整條放行(2026-09-07 實測)。
# **註解不是機制**(F-086):要讓那句話生效,它得是程式讀得到的東西。
#
# 其餘各項(`.dev/`、`__pycache__`、`.cache/`、`build/`)**本來就是給 repo 內用的**,
# 不在此列 —— 把它們一起收進來等於把整份許可表關掉。
#
# **分類必須是全的**:新增一項而忘了分類,由
# `TestUnallowedWriteTargets::test_every_allowed_target_is_classified_inside_or_outside`
# 擋下。少了那條,這裡就是第二份手工維護的名單,而兩份手工名單必分岔(票 29)。
OUTSIDE_REPO_ONLY = ("/dev/null", "/tmp/", "scratchpad")


# 會寫檔的指令,**由上面那份單一來源長出來**,寫成集合是為了逐 token 比對 ——
# 正規表示式找得到「有沒有」,找不到「寫到哪」。
# 從同一份長出來之後,「兩邊要一致」不再是一句註解,是**構造上不可能不一致**
#(而測試 `test_the_two_lists_agree_on_powershell_verbs` 守住往後有人拆開它)。
WRITE_COMMANDS = {c.lower() for c in POSIX_WRITE_COMMANDS + PS_WRITE_CMDLETS}

# 是不是 PowerShell 那半 —— 抽取規則不同(具名參數 vs 位置運算元)。
PS_WRITE_LOWER = {c.lower() for c in PS_WRITE_CMDLETS}

# 包裝器:真正的指令在它們後面一格。少了這個,`sudo rm -rf x` 的 rm
# 不在指令位置,運算元就掃不到。
WRAPPERS = {"sudo", "env", "time", "nohup", "xargs", "command"}

# ── 內嵌直譯器(票 112)──────────────────────────────────────────────────
#
# R7 的**偵測**這一側是白名單(`WRITE_CONSTRUCT` 列舉動詞、`>`、`<<`),
# 而 `python -c "open('pkg/evil.py','w').write('x')"` 三樣都不沾 ——
# 第一關就放行,連目標抽取都走不到(2026-09-07 實測)。
#
# **本條不解析引號裡的程式。** 一個字串參數裡的 Python / JS 是**資料不是 shell 語法**;
# 要判斷它會不會寫檔就得寫一個直譯器語意的分析器,而
# 「半套的解析器比零涵蓋更危險」是 R7 自己的原則(見本檔上方那段)。
# 所以只問一件**字串答得出來**的事:
# **指令位置是不是直譯器,而且它帶了「後面是程式碼」的旗標。**
INLINE_INTERPRETERS = {"python", "python3", "py", "node", "perl", "ruby",
                       "powershell", "pwsh"}

# 「下一個運算元是程式碼」的旗標。**列舉來源是各語言自己的旗標表,不是憑印象**
# (F-083:想不到不等於不存在)。
INLINE_CODE_FLAGS = {
    "python": ("-c",), "python3": ("-c",), "py": ("-c",),
    "node": ("-e", "--eval", "-p", "--print"),
    "perl": ("-e", "-E"),
    "ruby": ("-e",),
}

# PowerShell 另外處理:**具名參數可以縮寫**(`-Comm`、`-Co`、`-C` 都是 `-Command`),
# 所以比的是「這個參數是不是某個目標參數的前綴」,不是字面相等。
# `-EncodedCommand` 一併收 —— 那一支吃 base64,**內容連人都看不出來**,
# 漏掉它等於留一條看起來最無害的路。
_PS_CODE_PARAMS = ("command", "encodedcommand")

# **已宣告的守備範圍**(不是「檢查過沒事」):
#   - 組合短旗標(`sh -c` 之外的 `-xc` 這類)不認 —— 各語言規則不同,猜會錯
#   - `sh` / `bash` / `cmd` 的 `-c` **不在此列**:那一層是 shell 自己,
#     切段與動詞判定照舊適用,收進來會把每一條 `bash -c "…"` 變成不可判定
#   - 從 stdin 餵程式(`python < x.py`、`echo … | python`)不認 ——
#     那是重導向與管線,由 R7 既有的路徑判

# ── 環境前綴(票 158 A3 之一,U3-c)─────────────────────────────────────
#
# 指令位置前的 `VAR=value`、`env` 包裝器、PowerShell `$env:NAME=…` 會**改變程式的行為**
# (`PYTHONPATH` 讓同一支腳本載入別的模組),而那從指令字串上看不出來 ——
# 在這之前它們讓指令掉出許可清單,又因為「看不出寫入」被放行(U3)。
# 現在:有這種指派就擋,只放行下表。**例外只免這一條**,指令其餘部分照原流程判
# (`PYTHONIOENCODING=utf-8 python … > pkg/a` 仍會在目標抽取被擋)。
#
# **封閉集合,增刪由 Jeff 裁(票 158 A,2026-10-22)。** 值必須逐字等於允許值,
# 可帶一對單／雙引號;值裡有 `$`、反引號、空白或任何其他字元都不算例外。
ENV_PREFIX_ALLOWED = {
    "PYTHONIOENCODING": {
        "reason": "Windows 主控台預設 cp950,子行程輸出中文會壞;只改輸出編碼,不改載入或寫入行為",
        "values": frozenset({"utf-8"}),
    },
    "PYTHONUTF8": {
        "reason": "開 Python 的 UTF-8 模式,理由同上;只影響預設編碼",
        "values": frozenset({"1"}),
    },
}

# 第二組是下標(`NAME[0]=value`,票 158 A-h)或空;第三組是 `+`(附加,`NAME+=value`)
# 或空字串。**下標與附加一律不算例外**(票 158 A-d／A-h):
# 結果不是「變數等於這個逐字值」,例外表的「值逐字相等」對它無從成立。
_ENV_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?(\+?)=(.*)$", re.S)
# PowerShell `$env:NAME = …` **不錨在段首**(票 158 A-m,P-1):指派可以包在
# `if (…) { }`、`& { }`、`[void](…)` 裡,或接在 `$null = ` 之後 —— 只比段首就認不出。
# 用 `finditer` 在段內任何位置找;值另取(見 `_ps_env_assignments`)。
_PS_ENV_ASSIGN_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)\s*(\+?)=", re.I)
# PowerShell 的大括號寫法 `${env:NAME} = …`(票 158 A-h)。
_PS_ENV_BRACED_ASSIGN_RE = re.compile(
    r"^\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}\s*(\+?)=\s*(.*)$", re.I | re.S)

# 切 token 與去頭尾**只認空格、tab、換行**(票 158 A-h／A-j／A-k):shell 不在 U+00A0 這類字元上切字,
# 而 `str.split()`／無參數 `str.strip()` 會 —— `PYTHONUTF8=1<U+00A0>x` 會被切出
# 一個逐字等於允許值的 `PYTHONUTF8=1`,段尾的則被 `strip()` 直接吃掉。
# 只認空格、tab、換行(票 158 A-j／A-k):`\r`、`\f`、`\v` 在 bash 裡是字的一部分,當空白切會把
# `PYTHONUTF8=1<\v>X` 洗成 `1`;換行是為了捕捉換行後的指派而保守切——不等於解析 shell
# (引號、跳脫、內嵌程式碼裡的換行語意不同),副作用靠測試與審查確認。
_ASCII_WS = " \t\n"
_ASCII_WS_SPLIT_RE = re.compile(r"[ \t\n]+")

# 辨識前剝掉 token 開頭的非 ASCII 可見字元(票 158 A-m,P-2):PowerShell 把 U+00A0、`\f`、`\v`
# 當空白,`<U+00A0>$env:PYTHONPATH=x` 對它就是指派;切字與頭尾剝除仍照 bash 語意不動,
# 只在 `_bare`(辨識用)剝 —— 剝多了只會讓更多 token 被認成指派(多擋方向)。
_LEADING_JUNK_RE = re.compile(r"^[^\x21-\x7e]+")

# 辨識前再剝掉 token 開頭的群組字元 `(`、`)`、`{`、`}`、`!`(票 158 A-o):bash 的 `(`／`)` 是控制字元、
# 本身就會切字,閘門的切字不切它 —— 保留字後緊貼子殼層(`then (NAME=x cmd)`)是合法寫法,
# 那一格是 `(NAME=x`,錨在開頭的指派正規式比不中。段首由 `_strip_group_openers` 處理,
# 這裡對**每一個** token 都剝。只在 `_bare`(辨識用)剝;例外值仍只從原 token 取 ——
# 原 token 開頭帶括號 ⇒ 取不到純值 ⇒ 不可能是例外(多擋方向)。
_LEADING_GROUP_RE = re.compile(r"^[(){}!]+")

# shell **先展開再執行**的語法(票 158 A-h,裁 D 第 2 條)。閘門看的是展開前的字串,
# 展開之後的指令長什麼樣子判不出來 —— 非許可前綴段裡出現任一個就擋「無法解析」。
# `$[` 是舊式算術展開(票 158 A-j,S1):`$[PYTHONPATH=1]` 在變數已匯出時改到子程序環境。
_UNPARSEABLE_SYNTAX = ("$'", '$"', "${", "$(", "`", "<(", ">(", "$[")

# 辨識時再以群組字元切片(票 158 A-q,X1):bash 的 `(`／`)` 在字的**任何位置**都是切字點,
# 不只開頭 —— `then(NAME=x cmd)`、`case` 樣式結尾緊接的 `x)NAME=x`,那一格以字母開頭,
# 剝開頭(`_LEADING_GROUP_RE`)救不到。`{`／`}` 一併切(多擋方向)。只給辨識;
# 例外值仍只從原 token 取 —— 原 token 含任一括號 ⇒ 取不到純值 ⇒ 不可能是例外。
_GROUP_SPLIT_RE = re.compile(r"[(){}]+")

# PowerShell 動態求值(票 158 A-q,X3):把字串在**執行期**變成程式 ——
# `iex ('$env:PYTHON'+'PATH=x')` 的指派要等拼接完才存在,字串比對追不完拼接、格式化與變數,
# 所以名稱本身出現就擋「無法解析」。比對的是 `_bare` 後再以 `_GROUP_SPLIT_RE` 切片的每一片
# (接住 `iex('…')` 名稱與括號緊貼),不分大小寫。其他動態求值寫法見票 164〈待裁〉。
# `Invoke-Command`／`icm` 有正當的 `-FilePath` 用法,名稱本身不擋,列票 164 待裁。
_PS_DYNAMIC_EVAL = ("iex", "invoke-expression")
_PS_SCRIPTBLOCK = "[scriptblock]"

# 大括號計數時、大括號未關而引號不成對(票 158 A-q,X2):判不出 bash 怎麼讀那一段 ⇒ 當無法解析。
_UNBALANCED_QUOTE = "引號不成對"

# 大括號展開(票 158 A-j,F1):`env PYTHON{PATH,PATH}=x …` bash 展開成 `PYTHONPATH=x`,
# 閘門看展開前的字串比不中。`{` 單獨出現太多(`awk '{print}'`),不能用子字串 ——
# 只認「大括號內含逗號或 `..`」。**不排除空白**:`{PYTHONPATH=x,'FOO=1 bar'}` 大括號內帶
# 引號空白,bash 一樣展開成兩個指派;排除空白就比不中,採保守擋。
# 萬用字元 `*`／`?` 依賴當前目錄檔名,記票 164〈待查〉,不在這裡。
# **不用單一正規式**(票 158 A-m,P-3):選項本身含大括號時,`[^{}]` 碰到內層 `{` 就失敗,
# 而任何一條正規式都只涵蓋一種巢狀順序(`{PATH,{}}` 與 `{{},PATH}` 不可能同時對)。
# 改用深度計數,見 `_brace_expansion_hit`。

# 段首的群組符號(票 158 A-d):`(FOO=1 …)`、`{ FOO=1 …; }`、`! FOO=1 …`。
# 不剝的話第一個 token 不像指派,掃描在第一格就停下。
_GROUP_OPENERS = ("(", "{", "!")

# `>` / `>>` / `2>` 後面那一段就是重導向目標。`2>&1` 不算(fd 重導向,不落地)。
REDIRECT_RE = re.compile(r"(?<!\d)(?<!&)>>?\s*([^\s;&|>]+)")


# 段落切分 —— **單一來源**(票 76 A2)。許可判定與目標抽取原本各持一份:
# 許可那份少了單一 `|`,於是 `git log | tee pkg/evil.py` 整段被當 git 放行
# (管線後面那截才是真正在寫的東西,而它從來沒被看過);目標抽取那份有 `|`。
# **同一條規則兩份切段定義** —— POSIX_WRITE_COMMANDS 的註解記過同型教訓
# (票 29:兩份各自維護的名單必分岔,而註解宣稱的同步從未存在),修法相同:
# 只留一份,「兩邊要一致」從紀律變構造。
SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||;|\|")


def _split_segments(cmd):
    """認引號的切段(票 158 A-s,Y1):回 `(段清單, unbalanced)`。段是原字串的切片,不去引號、不去反斜線。

    bash 在引號內不切段;`SEGMENT_SPLIT_RE` 不認引號,引號裡的分隔符會把一個引號字串切成兩半,
    後段的引號因此不成對或配錯對,大括號展開就漏掉了。本掃描器自己的規則(**不是**任何 shell 的完整語意):

      單引號     到下一個單引號為止,內部沒有跳脫;緊接的第二個單引號視為重新開引號
                 (PowerShell 的 `''` 字面引號與 bash 的相鄰引號串接都被當成仍在引號內,方向保守)
      雙引號     到下一個未被反斜線跳脫的雙引號為止;`\\"` 視為跳脫、反引號是一般字元(bash 規則)
      引號外     反斜線跳過其後一個字元(bash 字面化)
      分隔符     引號外的 `&&`、`||`、`;`、`|` 才切 —— 集合與 `SEGMENT_SPLIT_RE` 相同;
                 單一 `&` 與換行仍不切(票 164)

    PowerShell 的 `\\` 是字面、`` `" `` 才是跳脫,讀法與上面不同 —— 本掃描器只照 bash 規則,
    PowerShell 讀法下的分隔符由原切法那一輪補(`_both_splits`,Jeff 裁 A)。

    `unbalanced` 只表示本掃描器判為結束時仍在引號內、或以引號外反斜線結尾,
    **不等於** shell 的解析結果;呼叫端不因此擋。
    """
    segments = []
    quote = None
    start = 0
    i = 0
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if quote == "'":
            if c == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if cmd.startswith("&&", i) or cmd.startswith("||", i):
            segments.append(cmd[start:i])
            i += 2
            start = i
            continue
        if c in ";|":
            segments.append(cmd[start:i])
            i += 1
            start = i
            continue
        i += 1
    segments.append(cmd[start:])
    return segments, quote is not None or i > n


def _both_splits(cmd):
    """`[原切法段清單, 認引號切法段清單]`(票 158 A-s,Jeff 裁 A)。

    同一條指令字串 bash 與 PowerShell 都可能執行,兩邊對引號與跳脫的讀法不同;
    只用認引號切法,另一種讀法下的分隔符會被吞進同一段。兩種都跑、任一種判擋就擋 ——
    原切法那一輪一字不改,舊行為是新行為的子集(多擋方向)。
    """
    return [SEGMENT_SPLIT_RE.split(cmd), _split_segments(cmd)[0]]


def _allowed_cmd_prefix(seg):
    """這一段是不是以許可指令開頭。**前綴後須為空白或字串尾**(票 76 A1)。

    裸的 `startswith` 沒有邊界:`gitfoo`、`github-cli`、`pipx` 都以許可詞開頭,
    整段(含重導向)因此免檢 —— F-051 邊界家族,F-117 記的三處之一。
    以 `/` 結尾的前綴(`python .claude/`)自帶邊界:斜線本身就是分隔符,
    `.claudefoo` 從構造上 startswith 不到它,所以那一類維持原樣。
    """
    for p in BASH_ALLOWED_CMDS:
        if p.endswith("/"):
            if seg.startswith(p):
                return True
        elif seg == p or (seg.startswith(p) and seg[len(p)] in " \t"):
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# 「切不乾淨」的字元層級訊號(票 21 E/F)
#
# **不造 tokenizer。** shlex 兩個模式都量過,兩個都不能用:
#   posix=True   E/F 切得完美,但 `rm C:\Users\fake\thing.py`
#                -> `C:Usersfakething.py`(反斜線被當跳脫,Windows 路徑毀了)
#   posix=False  Windows 路徑正確,但 E 裂成 `"pkg"` + `/"thing.py"`(比現行更糟)
#
# **posix=True 那條是「半套解析比零解析危險」的直接證據**:它產生一個
# 看起來像路徑、實際不存在的字串,然後那個字串會被拿去比對許可清單。
# 零解析至少知道自己是零。
#
# 所以改成偵測**可列舉的模糊訊號**,命中就 refuse ——
# 不解析、不猜、不報路徑。修掉的正是本票的標題病:
# `rm pkg/my\ file.py` 從「捏造一個不存在的 file.py」變成「說我切不動」。
_ESCAPED_SPACE_RE = re.compile(r"\\[ \t]")

# 訊息用的佔位項。**與「(解析不出寫入目標)」分開** —— 兩者的處置不同:
# 這一個是「引號寫法讓切分有多種讀法」,人可以改寫指令;
# 那一個是「動詞認得但運算元掃空」,通常要換工具。
AMBIGUOUS_QUOTING = "(引號或跳脫使目標無法可靠切分)"


def _quoting_is_ambiguous(seg):
    """這一段的引號/跳脫,能不能可靠地切成 token?

    兩個訊號,都是字元層級的,**不需要理解語法**:

      跳脫空白   反斜線後面接空白 -> 那個空白到底是分隔符還是檔名的一部分,
                 從字串本身答不出來
      引號殘留   剝掉成對的外層引號之後,token 裡**還有**引號 ->
                 引號不在兩端,切分就不只一種讀法

    `"pkg/thing.py"` 剝完乾淨 -> 不命中(單純引號照樣正常運作)。
    `C:\\Users\\fake\\thing.py` 沒有引號、反斜線後面接的是字母 -> 不命中。
    """
    if _ESCAPED_SPACE_RE.search(seg):
        return True
    for tok in seg.split():
        if '"' not in tok and "'" not in tok:
            continue
        core = tok
        # **先剝掉 `VAR=` 前綴。** `PATH="$PATH:/x"` 的引號在 `=` 之後,
        # 不剝的話每一條帶引號的賦值都會被判成模糊 ——
        # 連 `export PATH="…"` 這種完全無害的都擋。
        # 那是 F-031 那條路的起點:沒擋住任何實際危險,卻穩定增加繞路成本,
        # 而繞路成本累積起來規則會被關掉。(本 repo 自己跑匯出時實撞一次。)
        assign = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", core)
        if assign:
            core = core[assign.end():]
        for q in ('"', "'"):
            if len(core) >= 2 and core[0] == q and core[-1] == q:
                core = core[1:-1]
                break
        if '"' in core or "'" in core:
            return True
    return False


def _mask_quoted(seg):
    """把**成對引號內部**的字元遮成 `\\x00`,**長度不變**。

    只用來讓 `REDIRECT_RE` 看不見引號裡的 `>` ——
    長度不變是為了讓比對到的偏移量能對回原字串取原文
    (重導向目標本身可能就在引號裡:`> "out file.txt"`)。

    **前提是引號成對且無跳脫空白**,而那是 `_quoting_is_ambiguous`
    先擋掉的 —— 走到這裡的段落必然滿足。**順序不能反**:
    先遮蔽、後 refuse 的話,遮蔽仍然是猜(票 21 的選型論證)。

    引號字元本身不遮 —— 它們是邊界,遮掉的話 token 化會走樣。
    """
    out = list(seg)
    quote = None
    for i, ch in enumerate(seg):
        if quote is None:
            if ch in ('"', "'"):
                quote = ch
        elif ch == quote:
            quote = None
        else:
            out[i] = "\x00"
    return "".join(out)


def _resolves_inside_repo(tok):
    """這個目標字串解析之後,落在這個 repo 裡面嗎。**判不出來一律回 True。**

    **相對路徑以 repo 根為基準** —— 那是 Bash 指令的 cwd 在絕大多數情況下的位置,
    而**真正的 cwd 不在字串裡**(`gate.py` 開頭那段「答案不在字串裡的東西,
    再多解析也拿不到」)。所以這裡不猜 cwd,只回答一個更窄的問題:
    「把它當成 repo 內的相對路徑來看,它落在 repo 裡嗎」。

    **比對前先 `realpath`**:`tmp/../pkg/x.py` 與 `pkg/x.py` 是同一個地方,
    而字串比對看不出來(`is_source_path` 的票 82 是同一課)。

    **前綴要帶邊界**:比的是 `root + os.sep`,不是裸 `startswith(root)` ——
    否則 `C:\\projects\\agent-gates-2` 會被判成在 `C:\\projects\\agent-gates` 裡面
    (F-051 邊界家族;`g1_guard.py` 的 docstring 早就寫過同一句)。

    **`normcase` 兩邊都套**:Windows 的路徑不分大小寫,`C:\\PROJECTS\\…` 與
    `C:\\projects\\…` 是同一個地方;POSIX 上 `normcase` 是恆等函式,不影響。

    **fail-closed 方向**:`realpath` 丟例外(路徑裡有非法字元、權限問題…)時回
    `True` = **當作在 repo 內** = 那幾項「repo 外才成立」的許可不適用 = 更嚴。
    """
    try:
        root = os.path.normcase(os.path.realpath(ROOT))
        p = os.path.normcase(os.path.realpath(os.path.join(ROOT, tok)))
    except Exception:
        return True
    return p == root or p.startswith(root + os.sep)


def _target_allowed(token):
    """這個寫入目標在不在許可清單裡。**路徑成分比對,不是子字串**(票 76 A3)。

    子字串的 `in` 沒有邊界:`mybuild/x` 含 `build/`、`x.dev/y` 含 `.dev/`、
    `myscratchpad_notes.py` 含 `scratchpad` —— 全部被誤判成許可(F-051 家族,
    F-117 記的三處之一)。正典形狀照 scanner.py 的兩種錨定:成分兩側補分隔符,
    讓「成分在開頭 / 中間 / 結尾」用同一個式子判,而且兩側必然是邊界。

    以 `/` 結尾的清單項(目錄)**不吃尾端補位**:`.dev/` 要求斜線真的出現在
    目標字串裡 —— 否則 `rm -rf .dev` 這種**刪目錄本體**的指令會因為補位
    變成許可,而舊行為擋它(證據目錄不是「`.dev/` 底下的流量」)。

    **兩種錨定,不要合成一種**(票 111,補上票 76 A3 沒補的那一半):
    成分邊界回答「`mybuild` 是不是 `build`」,**根錨定**回答
    「這個 `tmp` 是系統的那個,還是 repo 裡的那個」——
    上面那段 docstring 從票 76 起就引用了 `scanner.py` 的兩種錨定,而只實作了前者。
    **引用一份正典不會讓你實作它。**
    """
    tok = token.strip().strip('"').strip("'").replace("\\", "/")
    haystack = "/" + tok.lstrip("/")
    inside = _resolves_inside_repo(tok)
    for t in BASH_ALLOWED_TARGETS:
        # 「在 repo 之外才成立」的許可,對解析後落在 repo 內的目標不適用。
        # 方向只有這一個:**repo 之外的判定一個字都沒動**(票 111 反控 ④)。
        if inside and t in OUTSIDE_REPO_ONLY:
            continue
        needle = "/" + t.strip("/") + "/"
        if t.endswith("/"):
            if needle in haystack:
                return True
        elif needle in haystack + "/":
            return True
    return False


def _write_targets(command):
    """這條指令的**全部**寫入目標,不論許不許可。回 `(targets, unclear)`。

      targets   依出現順序的**原始 token**(引號未剝)。`None` 標記一個
                「引號或跳脫切不乾淨」的段 —— 位置保留,R7 的點名順序才不變。
      unclear   有沒有抽不出或模糊的段(含 `None`,或一個目標都沒抽到)。

    與許可過濾拆開(票 158 C0-3b):R11 要的是**全部**目標,而 `.dev/` 許可目標
    正是它不能經過的那一層(W2)。本函式也不經過 `bash_write_violation` 的
    許可前綴 —— `git show … > 站牌` 這類要抽得到(W3)。
    """
    targets = []
    # **先按分隔符切段再解析。** 不切的話,運算元會一路吃過 `;` 吃到下一段:
    # `rm -rf x; cd y && ls` 會把 `cd`、`y`、`ls` 全當成 rm 的目標。
    # 分隔符還可能**黏在 token 上**(`fresh9;`),所以用切的,不是比對 token。
    # 切段定義與許可判定同一份(票 76 A2,見 SEGMENT_SPLIT_RE)。
    # 兩種切法的段取聯集,原切法在前、重複的段只留一份(票 158 A-s,見 `_both_splits`)。
    segments = []
    for split in _both_splits(command):
        for s in split:
            if s.strip() and s not in segments:
                segments.append(s)
    # **兩個變數,不是一個**(票 36)。原本只有 `saw_construct`,於是
    #   「有寫入構造」與「抽到了目標」混成同一件事 —— 而它們不是:
    #   動詞認得(construct=True)但運算元全被跳過(target=False)時,
    #   舊碼不補佔位項、回空串列,呼叫端看到空就放行 = **fail-open**。
    # 實測穿過去的:`rm -- -weird.py`(`--` 後的檔名以 `-` 開頭被當旗標)、
    # `Copy-Item .cache/x.json pkg/thing.py`(只取第一個運算元,而它剛好許可,
    # 目的地從頭到尾沒被看過)。
    saw_construct = False
    saw_target = False           # 有沒有**抽到任何目標**(不管許不許可)
    for seg in segments:
        if _quoting_is_ambiguous(seg):
            # 切不乾淨 -> **不抽運算元**(票 21 E/F)。
            # 抽了才是禍:舊碼會從 `rm pkg/my\ file.py` 生出一個
            # **指令裡根本沒有**的 `file.py`,而人會相信它。
            #
            # **但引號外的真重導向照樣要抓。** `echo "a -> b" > out.txt`
            # 的引號內有 `->`(讓這一段變模糊),而 `> out.txt` 是真的在寫檔 ——
            # 因為模糊就整段放過,等於**把誤擋換成漏擋**,而那個方向更糟:
            # 誤擋會被抱怨,漏擋不會有人發現。
            saw_construct = True
            saw_target = True            # 已經有結論,不要再落到「解析不出」那句
            for m in REDIRECT_RE.finditer(_mask_quoted(seg)):
                targets.append(seg[m.start(1):m.end(1)])
            targets.append(None)         # 呼叫端換成 AMBIGUOUS_QUOTING
            continue
        # **重導向只在引號外算數**(票 21 標本 3)。
        # `sed 's/…/<x>/g'` 的 `>` 在引號裡,它不是 shell 重導向 ——
        # 舊碼把它當成重導向,於是生出 `/g` 這種垃圾目標。
        # 遮蔽保長度,所以比對到的偏移量可以回原字串取**原文**
        #(重導向目標本身可能就在引號裡:`> "out file.txt"`)。
        masked = _mask_quoted(seg)
        for m in REDIRECT_RE.finditer(masked):
            saw_construct = True
            saw_target = True
            targets.append(seg[m.start(1):m.end(1)])

        tokens = seg.replace("\t", " ").split()
        # **只認指令位置的 token。** `rm` / `cp` / `install` 是不是寫入指令,
        # 取決於它在不在指令位置 —— `echo "install exit=$?"` 裡的 `install`
        # 是散文,`python x.py install` 裡的是參數。
        # 不分位置的話,一個字出現在引號裡就會觸發整套運算元掃描(F-078 家族)。
        i = 0
        while i < len(tokens) and (
                "=" in tokens[i] and not tokens[i].startswith("-")
                and "/" not in tokens[i].split("=", 1)[0]
                or os.path.basename(tokens[i]).lower() in WRAPPERS):
            i += 1                       # 跳過 FOO=bar 前綴與 sudo/env/time 之類
        verb = (os.path.basename(tokens[i].strip('"').strip("'")).lower()
                if i < len(tokens) else None)
        if verb in WRITE_COMMANDS:
            saw_construct = True
            i += 1
            if verb in PS_WRITE_LOWER:
                # **PowerShell:只認可列舉的位置。** 動詞後面第一個運算元,
                # 加上 `-Path` / `-Destination` / … 後面那一個。其餘一律不當目標。
                #
                # 不沿用下面那個「跳過 -Flag、其餘都是目標」的迴圈:PowerShell 的
                # 具名參數帶值,`-Value hello -Encoding utf8` 會讓 `hello`、`utf8`
                # 全變成「寫入目標」—— 那是票 21 的病(**具體而錯誤的訊息
                # 比含糊而誠實傷害更大**,因為人會相信它然後去找一個不存在的路徑)。
                # 抽不到就讓下面的佔位項接手:**擋照擋,只是不亂猜。**
                # **取所有位置運算元,不只第一個**(票 36)。
                # 只取第一個的話,`Copy-Item A B` 抽到的是**來源** ——
                # 而來源只被讀、目的地才被寫。來源剛好許可時,
                # 目的地從頭到尾沒被看過 -> bad 空 -> 放行(實測穿過去)。
                #
                # 取全部**不會**把 `-Value hello` 的 `hello` 抓進來:
                # 下面的 `-Flag` 分支已經連它的值一起跳過,
                # 走到這裡的只有裸的位置運算元。
                #
                # 代價誠實寫出來:**抽取器分不出讀/寫方向**,
                # 所以 `Copy-Item A B` 的 A 也會被點名,而 A 其實只被讀。
                # 那是過度回報(fail-closed 方向),訊息的標注歸票 21。
                while i < len(tokens):
                    tok = tokens[i]
                    if tok.lower() in PS_PATH_PARAMS and i + 1 < len(tokens):
                        nxt = tokens[i + 1]
                        if not nxt.startswith("-"):
                            saw_target = True
                            targets.append(nxt)
                        i += 2
                        continue
                    if tok.startswith("-"):
                        i += 2 if (i + 1 < len(tokens)
                                   and not tokens[i + 1].startswith("-")) else 1
                        continue          # 具名參數連它的值一起跳過
                    saw_target = True
                    targets.append(tok)
                    i += 1
                continue
            while i < len(tokens):
                tok = tokens[i]
                if tok.startswith("-") or tok.startswith(">") or "<" in tok:
                    i += 1
                    continue
                if REDIRECT_RE.match(tok):
                    i += 1
                    continue
                saw_target = True
                targets.append(tok)
                i += 1

    return targets, (None in targets) or not saw_target


def unallowed_write_targets(command):
    """這條指令會寫到哪些**沒有被許可**的位置。回空串列 = 每個目標都許可。

    要問的是「**每一個**寫入目標都被許可嗎」,不是
    「指令字串裡有沒有出現過一個許可目標」。後者是原本的寫法,
    而它讓 `2>/dev/null` 變成萬用通行證:`rm -rf x >/dev/null`、
    `tee gate.py < evil 2>/dev/null` 全部放行(票 19)。

    兩類目標:
      重導向     `>` / `>>` 後面那一段
      寫入指令   `rm` / `cp` / `mv` / `tee` / … 的路徑運算元(旗標不算)

    **解析不出來時回一個佔位項(= 擋)**:半套的解析器比零涵蓋更危險,
    所以不確定往嚴的倒(ADR 0008 的同一句話)。

    抽取在 `_write_targets`(票 158 C0-3b 拆開),這裡只做許可過濾。
    """
    targets, _unclear = _write_targets(command)
    bad = []
    for t in targets:
        if t is None:
            bad.append(AMBIGUOUS_QUOTING)
        elif not _target_allowed(t):
            bad.append(t.strip('"').strip("'"))
    saw_target = bool(targets)   # 模糊段也算「已有結論」(它留下 None)

    # **三態,不是兩態**(票 36):
    #   抽到目標、有不許可的  -> bad 非空,擋並點名
    #   抽到目標、全部許可    -> bad 空且 saw_target -> **放行**
    #   一個目標都沒抽到      -> **擋**,而且說出來是解析失敗
    #
    # 舊碼的條件是 `not bad and not saw_construct`,於是第三態被吃進第二態:
    # 動詞認得(construct=True)但運算元全被跳過,回空串列 = 放行。
    # 判準是**抽到了沒有**,不是**有沒有寫入構造** —— 那是兩件事,
    # 混成一個變數就是這個洞的根(票 29 收窄抽取時沒有一起鋪底)。
    if not saw_target:
        # 看不懂就擋,而且**明說是看不懂** —— 絕不捏造一個看起來像路徑的東西。
        # 票 21 的標題病正是憑空生出路徑;擋得住而說不出來,好過擋得住而說錯。
        bad.append("(解析不出寫入目標)")
    # 去重但保留順序 —— 訊息要好讀,而重複的目標名沒有多給資訊
    seen, out = set(), []
    for b in bad:
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


# 刪除/改名的動詞 —— 它們的出口**不是** Write / Edit(那兩個工具做不到),
# 而是 `git rm` / `git mv`(`git` 在許可清單裡,一直都過得了)。
_DELETE_VERBS = ("rm", "rmdir", "del", "erase", "unlink",
                 "remove-item", "clear-item", "clear-content")
_RENAME_VERBS = ("mv", "move-item", "rename-item", "copy-item", "cp")


def _real_exit_for(cmd):
    """這條指令真正的出口是什麼。回 None 表示 Write / Edit 就是對的。

    票 13 的活標本:訊息說「請改用 Write / Edit」,而**那兩個工具不能刪除或改名** ——
    照著做的人會得出「這件事做不到」,然後發明一條繞路
    (本票原本的結論就是這樣長出來的:留著不刪,兩個檔案並存)。
    """
    toks = [os.path.basename(t.strip('"').strip("'")).lower()
            for t in cmd.replace("\t", " ").split()]
    if any(t in _DELETE_VERBS for t in toks):
        return "git rm"
    if any(t in _RENAME_VERBS for t in toks):
        return "git mv"
    return None


_SEG_CLIP = 60


def _clip_segment(seg):
    """訊息裡的段落要可讀 —— heredoc 切出來的段落可以帶著幾十行內文。

    **只動印出來的字,不動比對的字。** 吵鬧的訊號訓練人忽略訊號(F-031),
    而一份把整份內文倒出來的擋下訊息,讀者會直接跳過 —— 那等於訊息不存在。
    """
    s = " ".join(seg.split())
    return s if len(s) <= _SEG_CLIP else s[:_SEG_CLIP] + "…"


def _may_carry_an_inline_body(cmd):
    """這條指令可能夾帶「內文」(heredoc 或引號括起來的資料)嗎。

    **純包含測試,不解析。** 回 True 只讓訊息多印一段提示,回 False 也不改變
    任何判定 —— 所以這裡刻意寧可多印:誤印的代價是幾行字,
    漏印的代價是讀者照字面推論出「整條以 `git` 開頭就安全」,而那是錯的(票 57 ⑦)。

    **這不牴觸「不寫半套解析器」。** 那條規矩約束的是**判定**
    (`bad` 怎麼算、擋不擋),而這個述詞完全不參與判定 ——
    它的輸出只進訊息。**偵測要過度涵蓋,抽取才要誠實**,而這裡兩者都不是。

    要求同時有引號與分隔字元,是為了不讓 `printf 'a' >> log.md` 這種
    根本沒有內文可切的指令也吃到那三行提示。
    """
    if "<<" in cmd:
        return True
    if not ("'" in cmd or '"' in cmd):
        return False
    return any(sep in cmd for sep in (";", "&&", "||"))


def _r7_head(bad, mixed, offenders, cmd):
    """擋下訊息的第一段 —— **說出是哪一個前提沒滿足**(票 13 判準)。

    品質標竿是票 31 的 R2 訊息:說出判準、說出實際的位置、說出該做什麼。

    **票 57 ⑦:「逐段比對」那句原本掛在 `if mixed:` 底下,而
    `mixed = any(seg_ok) and offenders` 要求「至少有一段許可」。**
    heredoc 那條路徑上一段都不許可(`python` 不在 `BASH_ALLOWED_CMDS`),
    於是那句**一個字都印不出來** —— 實測訊息只有兩行,
    而那條指令根本沒在寫檔案(F-097)。票 13 修好的是 `mixed` 分支,
    heredoc 走的是另一條:**不是回歸,是同一張票的涵蓋缺口。**

    改成 `if offenders:`,兩條路徑各自說自己的話。
    **這是訊息的發出條件,不是判定** —— `bash_write_violation()` 對同一條
    指令的擋/放結論一個字都沒變,由 `test_the_verdict_is_untouched` 釘住。
    """
    exit_hint = _real_exit_for(cmd)
    # **空字串的目標不進訊息。** 票 13 第 3 項(目標欄空括號)當時判為
    # 「closed by 票 36」——`if not saw_target` 保證 `bad` **不是空 list**。
    # 但那擋不住 `bad` 裡夾著一個**空元素**:`"、".join` 會印出
    # `(…、)` 這種結尾,讀者看到的是一個沒有名字的目標。
    # **「清單非空」與「清單裡每一項都有內容」是兩件事**,票 36 只保證了前者。
    # 這裡只過濾**印出來的**那一份,`bad` 本身一個字都不動 —— 判定不受影響。
    shown = [b for b in bad if b and b.strip()] or list(bad)
    head = "[R7] 這個 Bash 指令會寫到沒有被許可的位置(%s)。\n" % "、".join(shown)
    if offenders:
        # **落出許可清單的是某一段,不是整條。** 不說的話,人看到 `git mv` 被擋
        # 會以為 git 不在清單裡,然後去改一個沒問題的地方(F-046 的形狀)。
        head += "     **許可是逐段比對的**(`&&` / `;` / `||` 各算一段)。\n"
        if mixed:
            head += ("     這幾段不在清單裡:%s\n"
                     "     其餘各段本來就許可 —— 把它們拿掉就過得了。\n"
                     % "、".join("`%s`" % _clip_segment(s) for s in offenders))
        else:
            # **「某一段落出清單」與「一段都沒有」的修法不同**,不能講成同一句:
            # 前者拿掉那一段就過得了,後者整條要換寫法。把後者說成前者,
            # 人會去刪一個刪不掉的前綴,然後得出「這件事做不到」(票 13 的形狀)。
            head += ("     而**沒有任何一段在清單裡** —— 不是某一段的問題,"
                     "整條要換寫法。\n")
    inline = _may_carry_an_inline_body(cmd)
    if inline:
        # **切分不認引號、不認 heredoc 內文。** 不說這件事的話,
        # 讀者會把上面那句讀成「講的是 shell 的指令分隔符」,
        # 於是推論出「整條以 git 開頭就安全」—— 而實測不是(F-097 資料點 3/5/6/7)。
        head += ("     **切分不認引號,也不認 heredoc 內文**:`<<'EOF'` 到 `EOF` 之間、\n"
                 "     以及引號裡的每一個 `;` / `&&` / `||`,一樣會被切成一段。\n"
                 "     所以「整條以 `git` 開頭」不代表安全 —— 訊息或腳本內文裡的一個分號,\n"
                 "     就會切出一段不以許可前綴開頭的段落。\n"
                 "     出口:**內文用 Write 寫成檔案**,再 `git commit -F <路徑>`\n"
                 "     或 `python <路徑>` 餵進去 —— 內文完全不進指令字串,\n"
                 "     就沒有東西可以被切。\n")
    if exit_hint:
        head += ("     **Write / Edit 不能刪除或改名** —— 這條的出口是 `%s`"
                 "(`git` 在許可清單裡)。\n" % exit_hint)
    elif not inline:
        # 內文那一段**已經指名了更精確的出口**(寫成檔案再餵進去)。
        # 後面再補一句「請改用 Write / Edit」是把讀者從精確的出口拉回模糊的那個 ——
        # 票 13 的形狀:訊息的最後一句最容易被當成結論,而它比上一句弱。
        head += "     請改用 Write / Edit。\n"
    return head


def _inline_code_flag(name, tok):
    """`tok` 是不是 `name` 這個直譯器的「後面是程式碼」旗標。"""
    low = tok.lower()
    if name in ("powershell", "pwsh"):
        bare = low.lstrip("-")
        return bool(bare) and any(p.startswith(bare) for p in _PS_CODE_PARAMS)
    return low in INLINE_CODE_FLAGS.get(name, ())


def inline_interpreter_hit(command):
    """指令裡有沒有「內嵌直譯器」。回 `(直譯器名, 旗標原文)` 或 `(None, None)`。

    **錨在指令位置,不是「字串裡有沒有出現 python -c」**(F-051 邊界家族):
    `git commit -m "改了 python -c 那條規則"` 的指令位置是 `git`,不算 ——
    否則本 repo 每天都在做的事會被擋,而誤擋的規則會被整條關掉(F-031)。

    指令位置要跳過兩種前置 token,**兩種都是實際在用的寫法**:
      環境變數指派  `PYTHONIOENCODING=utf-8 python -c …`(本 repo 的報告裡到處都是)
      包裝器        `sudo python -c …`(`WRAPPERS` 為了同一個理由早就存在)
    少了任一種,本規則自帶一條一行的繞道。

    逐段判(`SEGMENT_SPLIT_RE`,與許可判定同一份切段來源,票 76 A2)——
    `git status && python -c "…"` 的第二段一樣要判。
    兩種切法各判一輪,任一命中即命中(票 158 A-s,見 `_both_splits`)。
    """
    for seg in [s for split in _both_splits(command or "") for s in split]:
        toks = seg.split()
        i = _command_position(toks)
        if i >= len(toks):
            continue
        name = _program_name(toks[i])
        if name not in INLINE_INTERPRETERS:
            continue
        for tok in toks[i + 1:]:
            if tok.startswith("-") and _inline_code_flag(name, tok):
                return name, tok
    return None, None


def _command_position(toks):
    """跳過前置的包裝器與環境變數指派,回指令位置的索引(可能等於 `len(toks)`)。

    `inline_interpreter_hit` 與量測的 `undecidable_interpreter_call` 共用這一份 ——
    兩處各自跳的話,「誰算直譯器呼叫」會在兩處各自漂移。
    """
    i = 0
    while i < len(toks) and (
            toks[i].lower() in WRAPPERS
            or ("=" in toks[i] and not toks[i].startswith("-"))):
        i += 1
    return i


def _program_name(tok):
    """指令位置那個 token 的程式名:去引號、取 basename、小寫、去 `.exe`。"""
    name = os.path.basename(tok.strip('"').strip("'").replace("\\", "/")).lower()
    if name.endswith(".exe"):
        name = name[:-len(".exe")]
    return name


def _unquote_once(value):
    """剝掉**一對**成對的單／雙引號。只剝一層,不處理跳脫。"""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _strip_group_openers(toks):
    """剝掉段首的群組符號:第一個 token 開頭的 `(`(可多個),以及獨立的 `(`/`{`/`!`。

    非段首的括號由 `_bare` 處理(票 158 A-o;理由見 `_LEADING_GROUP_RE`)。
    """
    toks = list(toks)
    while toks:
        head = toks[0].lstrip("(")
        if head in ("",) + _GROUP_OPENERS:
            toks.pop(0)
            continue
        toks[0] = head
        break
    return toks


def _assignment(m, name_group, op_group, value_group, sub_group=None):
    """指派比對結果 → `(名, 值原文)`;附加(`+=`)或下標(`NAME[…]=`)的值記 None —— 沒有逐字值可比。"""
    if m.group(op_group) or (sub_group is not None and m.group(sub_group)):
        return m.group(name_group), None
    return m.group(name_group), m.group(value_group)


def _bare(tok):
    """辨識用的純文字:拿掉所有反斜線跳脫(`\\=` → `=`、`\\s` → `s`)與所有引號字元。

    **比對前一律先去引號、去跳脫、取程式名(票 158 A-f)**:shell 交給 `env`／`sudo` 的是
    去引號後的字串,閘門看的是原字串,兩邊看到的不一樣就是洞。
    最後再剝掉開頭的 `$`(票 158 A-h):`$'PYTHONPATH=x'` 才認得出是指派。
    這類段其實已被 `_UNPARSEABLE_SYNTAX` 擋成無法解析,這裡是雙保險。

    **只給辨識(是不是指派形狀),不給判例外** —— 它不是 shell 的實際語意:
    單引號裡的反斜線 shell 會保留,`'PYTHONUTF8=\\1'` 程式收到的是 `\\1`,
    拿 `_bare` 的值去比例外表就會被洗成 `1`。
    引號去掉全部而不只成對:`seg.split()` 會把一個引號字串切成好幾個 token
    (`env -S 'PYTHONPATH=x …'` 的那一格是 `'PYTHONPATH=x`),也接住 `"PYTHON"PATH=x`。
    第一步先剝開頭的非 ASCII 可見字元(票 158 A-m,P-2;理由見 `_LEADING_JUNK_RE`),
    再剝開頭的群組字元(票 158 A-o;理由見 `_LEADING_GROUP_RE`),兩者交替到不再變化。
    """
    prev = None
    while tok != prev:
        prev = tok
        tok = _LEADING_GROUP_RE.sub("", _LEADING_JUNK_RE.sub("", tok))
    return (re.sub(r"\\(.?)", r"\1", tok, flags=re.S)
            .replace("'", "").replace('"', "").lstrip("$"))


def _prefix_assignment(tok):
    """指派形狀 token → `(名, 可比例外的值或 None)`;不是指派形狀 → None。

    **辨識看 `_bare`,例外的值只從原 token 取(不經 `_bare`)**:原 token 含反斜線、
    下標(`NAME[…]=`)、附加(`+=`)、或要剝超過一對引號才看得出指派 ⇒ 值記 None,
    不可能是例外。無法確認實際語意逐字等於允許值 ⇒ 擋。
    辨識用值再以群組字元切片,**任一片**是指派就收,名字取該片(票 158 A-q,X1;
    理由見 `_GROUP_SPLIT_RE`);原 token 含任一括號 ⇒ 值記 None。
    """
    m = None
    for piece in _GROUP_SPLIT_RE.split(_bare(tok)):
        m = _ENV_ASSIGN_RE.match(piece)
        if m:
            break
    if not m:
        return None
    if m.group(2) or m.group(3) or "\\" in tok or _GROUP_SPLIT_RE.search(tok):
        return m.group(1), None
    exact = _ENV_ASSIGN_RE.match(tok)
    if exact:
        return _assignment(exact, 1, 3, 4, sub_group=2)
    inner = _unquote_once(tok)
    exact = _ENV_ASSIGN_RE.match(inner) if inner != tok else None
    if (exact and not exact.group(2) and not exact.group(3)
            and not any(q in exact.group(4) for q in "'\"")):
        return exact.group(1), exact.group(4)
    return m.group(1), None


def _ps_env_assignments(seg):
    """段內**每一個** PowerShell `$env:NAME = …` 指派:`[(名, 值或 None)]`(票 158 A-m,P-1)。

    值取 `=` 之後到段尾。值裡還有另一個 `$env:` 指派、`;`、`}`、`)`、引號不成對,
    或是 `+=` ⇒ 值記 None —— 指派包在區塊或括號裡時,段尾不是值的結尾,
    無法確認逐字值就不可能是例外(多擋方向)。`$env:NAME` 後面沒有 `=` 是讀取,不收。
    """
    out = []
    for m in _PS_ENV_ASSIGN_RE.finditer(seg):
        value = seg[m.end():].strip(_ASCII_WS)
        if (m.group(2) or _PS_ENV_ASSIGN_RE.search(value)
                or any(c in value for c in ";})")
                or value.count("'") % 2 or value.count('"') % 2):
            value = None
        out.append((m.group(1), value))
    return out


def _env_prefix_assignments(seg):
    """一段指令裡**每一個**指派形狀的 token:`[(名, 值原文或 None)]`
    (None = 附加、下標,或無法確認逐字值)。

    PowerShell `$env:NAME = value` 在段內任何位置都找(`_ps_env_assignments`);
    `${env:NAME} = value` 只比段首(`${` 本來就擋成無法解析,這裡只為訊息點名);
    其餘逐 token 判,段首群組符號先剝掉。

    **不找「指令位置」,整段保守擋(票 158 A-h,Jeff 2026-10-27 裁 D)**:
    指令位置在 shell 文法裡寫法太多 —— 包裝器帶旗標、未列名啟動器、引號與跳脫、
    重導向夾在指派前、保留字開頭、展開 —— A-d 到 A-f 逐形補了三輪,A-g 審查
    第四輪仍找到漏。所以改成:這一段裡有指派形狀就當前綴判,不論它在指令位置前或後。
    包裝器、旗標、保留字、重導向都不是指派形狀,略過即可,不用認。
    **代價是多擋**:`make A=1`、`sudo -u root make A=1` 的 `A=1` 其實是程式參數,也會被擋;
    這是 Jeff 接受的「看不懂就擋」。

    單一 `&` 與換行不是切點,`git status & FOO=1 …` 在進到這裡之前就被許可前綴放行 ——
    那是另一個洞(票 164),本函式不處理。
    """
    seg = seg.strip(_ASCII_WS)
    toks = _strip_group_openers(_ASCII_WS_SPLIT_RE.split(seg))
    out = _ps_env_assignments(seg)
    m = _PS_ENV_BRACED_ASSIGN_RE.match(" ".join(toks))
    if m:
        name, value = _assignment(m, 1, 2, 3)
        out.append((name, value if value is None else value.strip(_ASCII_WS)))
    for tok in toks:
        assignment = _prefix_assignment(tok)
        if assignment is not None:
            out.append(assignment)
    return out


def _brace_expansion_hit(seg):
    """段原文裡的大括號展開:`["{…,…}"]`、`["{a..b}"]`、兩者或空(票 158 A-j／A-m,P-3)。

    逐字元掃描、維護深度堆疊,每一層各記「這一層自己有沒有看到 `,`／`..`」;
    遇 `}` 彈出的那一層有看到 ⇒ 命中。巢狀順序不影響(`{PATH,{}}`、`{{},PATH}` 都中)。
    深度 0 的 `,`／`..` 不算。**不成對的大括號不算命中**(多出的 `}`、掃完仍未關的 `{`):
    bash 只展開同一個字裡成對的 `{…}`;`{ cmd; }` 群組被 `;` 切段後留下的單個 `{`
    在 bash 也不是展開 —— 當命中會把群組裡的指派改判成「無法解析」。
    代價(多擋):大括號內有逗號、且大括號沒被引號保護的程式文字也會中。

    **被保護的字元不參與計數**(票 158 A-q,X2):單引號內到下一個單引號、雙引號內到下一個
    未跳脫的雙引號、引號外反斜線之後的一個字元,全部跳過 —— bash 不把被保護的 `{`／`}`／`,`
    當展開語法,`{'}',NAME}` 照樣展開;不跳過就會在被保護的 `}` 提早彈出外層而比不中。
    段結束時仍在引號內:大括號未關 ⇒ 命中(`_UNBALANCED_QUOTE`;展開中途斷引號,判不出 bash
    怎麼讀);沒有未關的大括號 ⇒ 停止計數、不新增命中(票 158 A-q 續做,Jeff 裁 C)。
    整條引號不成對的處理(票 158 A-s):段由 `_both_splits` 切出,認引號那一輪的 `unbalanced`
    只表示本站掃描器判為引號不平衡,**不等於** shell 的解析結果,本條不因此擋;另一種讀法下的
    分隔符由原切法那一輪照舊切出;含寫入構造者由既有 `_quoting_is_ambiguous` refuse 路徑擋。
    """
    stack = []
    hits = []
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"":
            end = _closing_quote(seg, i)
            if end < 0:
                if stack and _UNBALANCED_QUOTE not in hits:
                    hits.append(_UNBALANCED_QUOTE)
                return hits
            i = end + 1
            continue
        if c == "{":
            stack.append(set())
        elif c == "}":
            if stack:
                for sym in ("{…,…}", "{a..b}"):
                    if sym in stack[-1] and sym not in hits:
                        hits.append(sym)
                stack.pop()
        elif stack and c == ",":
            stack[-1].add("{…,…}")
        elif stack and seg.startswith("..", i):
            stack[-1].add("{a..b}")
        i += 1
    return hits


def _closing_quote(seg, i):
    """`seg[i]` 是引號:回對應的關閉引號位置,沒有 ⇒ -1。

    雙引號內反斜線跳脫下一個字元;單引號內沒有跳脫(bash 語意)。
    """
    quote = seg[i]
    j = i + 1
    while j < len(seg):
        if quote == '"' and seg[j] == "\\":
            j += 2
            continue
        if seg[j] == quote:
            return j
        j += 1
    return -1


_PS_EVAL_LEAD = "&(){}!'\""
_PATH_SEP_RE = re.compile(r"[\\/]")


def _ps_eval_name(tok):
    """原 token 是不是 PowerShell 動態求值的名稱:回 `_PS_DYNAMIC_EVAL` 裡的那一個或 None(票 158 A-s,Y2)。

    PowerShell 的呼叫運算子可以緊貼名稱(`&iex`、`&"iex"`),cmdlet 也可以用模組限定名
    (`模組名\\Invoke-Expression`)—— `_bare` 不剝 `&`、不取最後一段,兩種都比不中。
    取小寫,反覆剝開頭的非 ASCII 可見字元、`&`、括號類、`!`、引號;剝尾端的引號、`)`、`;`;
    再以 `_GROUP_SPLIT_RE` 切片。比對兩種順序:整段取最後一個 `\\`／`/` 之後再切片,
    以及先切片再對每一片取最後一段 —— 名稱後緊貼的括號引數裡有斜線時,前者會取到引數那一段。
    """
    name = tok.lower()
    prev = None
    while name != prev:
        prev = name
        name = _LEADING_JUNK_RE.sub("", name).lstrip(_PS_EVAL_LEAD)
    name = name.rstrip("'\");")
    pieces = _GROUP_SPLIT_RE.split(_PATH_SEP_RE.split(name)[-1])
    pieces += [_PATH_SEP_RE.split(p)[-1] for p in _GROUP_SPLIT_RE.split(name)]
    for piece in pieces:
        if piece in _PS_DYNAMIC_EVAL:
            return piece
    return None


def _unparseable_hits(seg):
    """段原文(不經 `_bare`)裡 shell 先展開再執行的語法符號:子字串清單,加上大括號展開
    (票 158 A-j,記成 `{…,…}` 或 `{a..b}`),再加上 PowerShell 動態求值字樣
    (票 158 A-q,X3;理由見 `_PS_DYNAMIC_EVAL`,訊息只列固定字面)。"""
    hits = [s for s in _UNPARSEABLE_SYNTAX if s in seg]
    for sym in _brace_expansion_hit(seg):
        if sym not in hits:
            hits.append(sym)
    for tok in _ASCII_WS_SPLIT_RE.split(seg):
        for piece in _GROUP_SPLIT_RE.split(_bare(tok)):
            name = piece.lower()
            if name in _PS_DYNAMIC_EVAL and name not in hits:
                hits.append(name)
        # 呼叫運算子緊貼、模組限定名(票 158 A-s,Y2);上面那條保留 —— 它接得住
        # 引號或跳脫夾在名稱中間的寫法,本條不剝那些,兩條都跑(多擋方向)。
        name = _ps_eval_name(tok)
        if name and name not in hits:
            hits.append(name)
    if _PS_SCRIPTBLOCK in seg.lower() and _PS_SCRIPTBLOCK not in hits:
        hits.append(_PS_SCRIPTBLOCK)
    return hits


def env_prefix_violation(command):
    """R7/環境前綴(票 158 A3 之一)。回 None 或擋下訊息。

    **只點名變數名,不印值** —— 值可能是任何東西(含 token),而這則訊息會進影子日誌。

    只看**非許可前綴段**(票 158 A-h,裁 D 字面):許可段裡的展開語法與指派屬切段問題(票 164)。
    每段先查原文有沒有 `_UNPARSEABLE_SYNTAX` 或大括號展開(不經 `_bare`),有 ⇒ 擋「無法解析」,
    訊息附列段內指派變數名 —— 變數名本來就在環境前綴訊息裡印,沒有新的外洩面。

    兩種切法各跑一輪(票 158 A-s,見 `_both_splits`),原切法那一輪先跑,任一輪有訊息就回先擋者;
    許可段照舊跳過,以各自切法判定。認引號那一輪的 `unbalanced` 不新增擋下(裁 C 保留,
    理由見 `_split_segments`)。
    """
    for segments in _both_splits(command or ""):
        msg = _env_prefix_round(segments)
        if msg:
            return msg
    return None


def _env_prefix_round(segments):
    """`env_prefix_violation` 對一種切法的段清單判一輪:回 None 或擋下訊息。"""
    bad = []
    for seg in segments:
        if _allowed_cmd_prefix(seg.strip()):
            continue
        assignments = _env_prefix_assignments(seg)
        hits = _unparseable_hits(seg)
        if hits:
            names = []
            for name, _value in assignments:
                if name not in names:
                    names.append(name)
            return (
                "[R7/無法解析] 這一段含 shell 先展開再執行的語法（%s）；段內指派變數：%s。"
                "閘門看的是展開前的字串，判不出實際指令——出口：改成不需要展開的寫法。"
                % ("，".join(hits), "，".join(names) or "無"))
        for name, value in assignments:
            entry = ENV_PREFIX_ALLOWED.get(name)
            if entry and value is not None and _unquote_once(value) in entry["values"]:
                continue
            if name not in bad:
                bad.append(name)
    if not bad:
        return None
    return (
        "[R7/環境前綴] 非許可前綴段裡有環境變數指派形狀:%s —— 不在例外表 "
        "`ENV_PREFIX_ALLOWED`,或值不是允許值。\n"
        "     前綴會改變程式的行為(例如 PYTHONPATH 讓同一支腳本載入別的模組),\n"
        "     而那從指令字串上看不出來 —— 看不出寫入不等於沒有寫入。\n"
        "     出口:拿掉前綴。例外表是封閉集合,增刪由 Jeff 裁。"
        % ", ".join(bad))


def undecidable_interpreter_call(command):
    """指令位置是直譯器的第一段:回 `(直譯器名, 第一個非旗標引數的 basename)`。

    不是 ⇒ `(None, None)`。basename 只有檔名、不含目錄;沒有非旗標引數時是 None。
    只給量測用(票 158 A3 之二),不參與判定。
    """
    for seg in SEGMENT_SPLIT_RE.split(command or ""):
        toks = seg.split()
        i = _command_position(toks)
        if i >= len(toks):
            continue
        name = _program_name(toks[i])
        if name not in INLINE_INTERPRETERS:
            continue
        target = None
        for tok in toks[i + 1:]:
            if not tok.startswith("-"):
                target = os.path.basename(
                    tok.strip('"').strip("'").replace("\\", "/")) or None
                break
        return name, target
    return None, None


def inline_interpreter_violation(command):
    """R7 的內嵌直譯器分支(票 112)。回 None(放行)或訊息。

    **訊息不得說「你寫了檔」** —— 那是具體而錯誤的訊息,而人會相信它然後去查
    一個不存在的寫入(票 21 付過這個代價)。要說的是**我判不出來**。
    """
    name, flag = inline_interpreter_hit(command)
    if not name:
        return None
    return (
        "[R7/內嵌直譯器] `%s %s` 後面是一段程式,而**那段程式會不會寫檔,"
        "從指令字串判不出來**。\n"
        "     不可判定就擋,這是 R7 既有的姿態往前一步:\n"
        "     R7 問『寫到哪』,抽不出來就 refuse;這一格連『有沒有在寫』都答不出來。\n"
        "     **本規則不解析引號裡的程式** —— 那是資料不是 shell 語法,\n"
        "     要判它得寫一個直譯器語意的分析器,而半套的解析器比零涵蓋更危險。\n"
        "     出口:用 Write 把那段程式寫成 `.scratch/<feature>/<名字>.py`,\n"
        "     再 `python .scratch/<feature>/<名字>.py` 跑它 ——\n"
        "     內文不進指令字串,就沒有東西需要被判定,而且 R1–R6 全部適用。\n"
        "     (唯讀診斷也一樣要走這條:判準是『判不判得出來』,不是『有沒有在寫』。)"
        % (name, flag))


def bash_write_violation(command):
    """R7:這個 Bash 指令會不會寫入 repo。回 None(放行)或訊息。"""
    return _bash_write_verdict(command)[0]


# `_bash_write_verdict` 的出口種類。量測只認這一種:R7 **看不出寫入**而放行。
R7_EXIT_UNDECIDABLE = "no-write-construct"


def _bash_write_verdict(command):
    """R7 的判定本體:回 `(訊息或 None, 出口種類)`。

    抽出來是為了讓 `mode_hook` 知道放行走的是哪一條出口(票 158 A3 之二的量測),
    而**不必在那裡重寫一份判定** —— 兩份判定必分岔。`bash_write_violation`
    只取第一格,介面不變。
    """
    if not command or not command.strip():
        return None, "empty"
    # 頭尾也只剝空格、tab、換行(票 158 A-h／A-j／A-k):U+00A0、`\f` 在段尾會被吃掉,
    # `PYTHONUTF8=1<U+00A0>` 洗成合法的 `1`。
    cmd = command.strip(_ASCII_WS)

    # **內嵌直譯器先判**(票 112):放在許可清單之前,因為許可是**指令前綴**的性質,
    # 而內嵌程式碼的不可判定性不會因為前綴被許可就消失 ——
    # 一個許可前綴不得成為夾帶任意程式碼的洗白管道。
    inline = inline_interpreter_violation(cmd)
    if inline:
        return inline, "inline"

    # 逐段比對:`a && b` 的每一段都要在許可清單裡才算數,
    # 否則 `git status && rm -rf x` 會整條被許可。
    # 前綴比對帶邊界(票 76 A1)—— `gitfoo` 不是 `git`,見 _allowed_cmd_prefix。
    # 兩種切法下每一段都許可才走這條出口(票 158 A-s,見 `_both_splits`);
    # 訊息用的 offenders／mixed 仍取原切法。
    splits = [[s.strip() for s in split if s.strip()] for split in _both_splits(cmd)]
    segments = splits[0]
    seg_ok = [_allowed_cmd_prefix(seg) for seg in segments]
    if all(split and all(_allowed_cmd_prefix(seg) for seg in split) for split in splits):
        return None, "allowed-prefix"
    # **哪幾段落出許可清單** —— 只拿來寫訊息,判定邏輯一個字都不動(票 13)。
    offenders = [seg for seg, ok in zip(segments, seg_ok) if not ok]
    mixed = any(seg_ok) and offenders

    # 環境前綴(票 158 A3 之一):放在「看不出寫入 ⇒ 放行」**之前** ——
    # 那條出口正是 U3 的洞:`FOO=1 python x.py` 掉出許可清單,又看不出寫入。
    # 例外表放行的指派只免這一條,下面照原流程判。
    env = env_prefix_violation(cmd)
    if env:
        return env, "env-prefix"

    if not WRITE_CONSTRUCT.search(cmd):
        return None, R7_EXIT_UNDECIDABLE

    # 「確定在 repo 外」與「不知道寫到哪」是兩件事:前者可以放行(repo 外是 G1 的事),
    # 後者必須擋。只放行前者 —— 而判準是**每一個寫入目標**都被許可,
    # 不是「指令字串裡出現過一個許可目標」(票 19,判錯對象第七例)。
    bad = unallowed_write_targets(cmd)
    if not bad:
        return None, "targets-allowed"
    return (_r7_head(bad, mixed, offenders, cmd) +
            "     理由不是風格:從指令字串解析『寫到哪』解不完,而半套的解析器\n"
            "     比零涵蓋更危險 —— 零涵蓋你知道它是零。所以入口收成一個,\n"
            "     走檔案工具的話 R1–R6 全部適用。\n"
            "     例外(附理由)在 gate.py 的 BASH_ALLOWED_CMDS / BASH_ALLOWED_TARGETS。\n"
            "     指令裡出現 /dev/null **不會**讓其他寫入一起免檢。"), "targets"


RESEARCH_ROOT = "research"


def _under_research(rel_path):
    """這個路徑在不在 research/ 底下。**邊界比對,不是前綴**(F-051):
    `research/x` 算,`research_utils/x` 不算。"""
    r = rel_path.replace("\\", "/")
    return r == RESEARCH_ROOT or r.startswith(RESEARCH_ROOT + "/")


def parses_as_python(content):
    """這段內容是不是合法 Python。

    `imports_research()` 對解析失敗一律回 True(fail-closed),那個方向是對的,
    但**它讓兩件事說不出差別**:「你 import 了 research」與「我看不懂這段碼」。
    擋下時把後者說成前者,會讓人去檢查一個根本沒問題的地方 ——
    誤導的訊息比沒有訊息貴,那是票 07 列的第一項代價。
    """
    try:
        ast.parse(content or "")
        return True
    except Exception:
        return False


def imports_research(content):
    """這段 Python 有沒有 import research/(頂層套件 `research`)。

    用 AST,不用字串比對 —— 字串比對分不開 `import research` 與 `import research_utils`,
    而那正是 F-051 的邊界問題。AST 給的是模組名,取頂層套件精確比對。

    **fail-closed**:解析不了(語法壞掉)一律當作**可能 import 了** ——
    「我看不懂這段碼」不能翻譯成「它沒 import research」(R8 是擋東西的規則,
    看不懂時只能更嚴)。
    """
    try:
        tree = ast.parse(content or "")
    except Exception:
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == RESEARCH_ROOT:
                    return True
        elif isinstance(node, ast.ImportFrom):
            # from research / from research.x import ...；相對 import(module=None)不算
            if node.module and node.module.split(".")[0] == RESEARCH_ROOT:
                return True
    return False


# 解碼順序。`latin-1` 永不失敗,所以最後一關保證有東西可判。
# 要找的東西(import 敘述、code 圍籬)全是 ASCII,亂碼不影響它們的可見性。
TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp950", "cp1252", "latin-1")


def decode_text(raw):
    """位元組 → 文字,依 `TEXT_ENCODINGS` 序。**永遠給得出東西**(latin-1 不會失敗)。

    ## 為什麼從 `read_text_or_none` 裡抽出來(票 133 批一)

    「**位元組從哪來**」與「**位元組怎麼解**」是兩件事,而在 commit 時點
    只有前者錯(該讀 index,讀了工作樹)。抽開之後來源可以換,
    **解碼這一半被兩條路原封不動共用** —— 另寫一套的話,
    cp950 那個假設(F-042 / F-064)會在新那條路上原地復活,
    而新那條路正是唯一會在 commit 跑的那條。

    ⚠ **與 `.claude/portable/scanner.py` 的 `decode_bytes` 刻意不同**:
    那邊多一層可讀性檢查與 fail-closed 出口(票 109 / 110),因為它要判
    「這串東西還算文字嗎」;這裡要判的是 import 敘述與 code 圍籬,
    **要找的東西全是 ASCII,亂碼不影響它們的可見性**,所以寧可拿到亂碼也要判。
    兩份不共用程式碼是票 42 的既有裁決(權威層不 import `portable/`)。
    """
    for enc in TEXT_ENCODINGS:
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("latin-1", "replace")


def read_text_or_none(abs_path):
    """**工作樹**那一份:讀成文字:**先拿位元組,再依序解碼**。

    只用 `io.open(..., encoding="utf-8")` 的話,zh-TW Windows 上以 cp950 存的 .py
    會丟 UnicodeDecodeError,而上游把它接成「跳過」或「空字串」——
    **整支檔案對規則隱形**。cp950 是那台機器的預設編碼,不是假想情況。
    F-042 / F-064 是同一個編碼假設的前幾次現身,這是同一家族。

    連位元組都拿不到(權限、路徑不存在)回傳 None —— 那是「**這個問題沒有答案**」,
    呼叫端必須 fail-closed。不得翻譯成「檔案是空的」:空檔案什麼都沒 import,
    而那正好是最鬆的答案。

    ⚠ **對象是檔案系統,而那不是每一個呼叫端都想要的**(票 133)。
    要判「這一份會不會進 commit」的人要的是 index ⇒ 用 `staged_text`。
    本支的正當呼叫端是前哨那條路(`content_after_edit` 算不出結果時的磁碟現況)
    與任何「就是要讀這個檔」的診斷。**簽名與行為一個字沒動。**
    """
    try:
        with io.open(abs_path, "rb") as f:
            raw = f.read()
    except Exception:
        return None
    return decode_text(raw)


def content_after_edit(path, tool_input):
    """這次寫入之後,檔案**會有的內容**。算不出來時回傳 None。

    規則問的是「檔案最終內容」的性質,而 Edit 的 `new_string` 是**片段**。
    片段的語法完整性跟那個問題沒有任何關係:函式內部每一行都是縮排的,
    所以「改一個函式裡的一行」在 .py 上幾乎必然 IndentationError,
    再乘上 `imports_research()` 的 fail-closed,得到的判定是
    **「片段不是合法 Python」⇒「它 import 了 research」**(票 07 / F-046)。

    **fail-closed 只保證失敗的方向,不保證問對了問題。**

    回傳 None 的語意是「算不出結果」,不是「沒事」:呼叫端退回磁碟現況,
    而磁碟也讀不到時各規則自己 fail-closed。**不得退回片段** ——
    退回片段就是把這個缺陷原地保留。

    套不上(anchor 不符或不唯一)也回 None:那次編輯本來就會失敗,
    不是規則該處理的情況。
    """
    ti = tool_input or {}
    if ti.get("content") is not None:
        return ti["content"]                      # Write:本來就是整檔內容

    edits = ti.get("edits")                       # MultiEdit
    if not isinstance(edits, list):
        if ti.get("new_string") is None:
            return None                           # 不是編輯形狀(NotebookEdit 等)
        edits = [ti]                              # Edit

    body = read_text_or_none(os.path.abspath(path))
    if body is None:
        return None
    for e in edits:
        if not isinstance(e, dict):
            return None
        old, new = e.get("old_string"), e.get("new_string")
        if old is None or new is None or old == "" or old not in body:
            return None
        body = (body.replace(old, new) if e.get("replace_all")
                else body.replace(old, new, 1))
    return body


RULE_CODE_RE = re.compile(r"\[(R\d+)(?:/[^\]]*)?\]")


def rule_codes(source_path=None):
    """本檔目前定義了哪些規則 —— 從**規則自己的擋下訊息**掃出來。

    不維護對照表:任何寫死條數或列表的驗收條件,下次加規則時不會有人記得改,
    而漏掉的那條不會有任何東西出聲。規則代號本來就寫在它自己的訊息裡,
    那是現場已有的事實,不必另外登記一份。

    `[R2/commit]` 這種帶子類的歸到 R2 —— 子類是同一條規則的不同時點,不是新規則。

    票 146 方向 B 之後,規則訊息也住在 redlight.py,列舉掃兩檔聯集。
    `source_path` 給定時掃該檔與其同目錄的 redlight.py(存在才掃)。
    """
    path = source_path or os.path.abspath(__file__)
    try:
        with io.open(path, encoding="utf-8") as f:
            codes = set(RULE_CODE_RE.findall(f.read()))
    except Exception:
        return set()
    sibling = os.path.join(os.path.dirname(os.path.abspath(path)), "redlight.py")
    if os.path.exists(sibling):
        try:
            with io.open(sibling, encoding="utf-8") as f:
                codes |= set(RULE_CODE_RE.findall(f.read()))
        except Exception:
            return set()
    return codes


def rule_sources(source_path=None):
    """規則列舉的來源逐檔現況(票 146 補鎖 4)。**不經 `_redlight()`**,redlight 缺失時仍可用。

    回傳 `{絕對路徑: {"exists", "readable", "complete", "codes"}}`,鍵為本檔(或 `source_path`)與同目錄的
    redlight.py。complete = exists and readable;不存在 ⇒ 全 False、codes 空;存在但讀不到 ⇒ exists True、
    其餘 False、codes 空。列舉成功不代表模組可執行 —— import authority 仍由 enforcement 路徑判斷。
    `rule_codes()` 的回傳型別不變。
    """
    path = os.path.abspath(source_path or __file__)
    out = {}
    for p in (path, os.path.join(os.path.dirname(path), "redlight.py")):
        entry = {"exists": os.path.exists(p), "readable": False, "complete": False, "codes": set()}
        if entry["exists"]:
            try:
                with io.open(p, encoding="utf-8") as f:
                    entry["codes"] = set(RULE_CODE_RE.findall(f.read()))
                entry["readable"] = True
            except Exception:
                entry["codes"] = set()
        entry["complete"] = entry["exists"] and entry["readable"]
        out[p] = entry
    return out


def _err(msg):
    """把訊息寫進 stderr,**明確用 utf-8**。

    直接 `sys.stderr.write` 會用主控台編碼,中文擋下訊息在 cp950 終端機上
    變成亂碼 —— 一個讀不懂的擋下訊息,人會照著繞而不是照著修,
    那跟沒有訊息差不多(F-031:壞掉的訊號訓練人忽略訊號)。
    """
    try:
        sys.stderr.buffer.write(msg.encode("utf-8"))
        sys.stderr.buffer.flush()
    except Exception:
        sys.stderr.write(msg)


def rel(path):
    try:
        return os.path.relpath(os.path.abspath(path), ROOT).replace("\\", "/")
    except ValueError:
        return path.replace("\\", "/")


STAGE_CARD_REL = ".dev/pipeline.json"


def is_stage_card_path(path):
    """R11(票 158 C0-2):這條路徑是不是本 repo 的站牌。

    **不用 `rel()`**:它把 `\\` 換成 `/`,而 POSIX 上反斜線是檔名字元 ——
    `.dev\\pipeline.json` 在那裡是另一個檔。先轉成 repo 內相對路徑,
    再 `normpath` + `normcase`,與同樣處理過的 `STAGE_CARD_REL` 比對;
    大小寫只在不分大小寫的平台視為同一路徑。
    轉不成 repo 內相對路徑(repo 外、不同磁碟)⇒ 不是站牌,R11 不判定。
    """
    try:
        rp = os.path.relpath(os.path.abspath(path), ROOT)
    except ValueError:
        return False
    rp = os.path.normcase(os.path.normpath(rp))
    if rp == os.pardir or rp.startswith(os.pardir + os.sep):
        return False
    return rp == os.path.normcase(os.path.normpath(STAGE_CARD_REL))


def stage_card_violation(path):
    """R11 的前哨述詞:`path` 是站牌 ⇒ `[R11]` 訊息,否則 None。

    只由 `mode_hook` 對檔案工具呼叫;`check()` 與 pre-commit 不判 R11(見 F-0017)。
    """
    if not is_stage_card_path(path):
        return None
    return ("[R11] %s:.dev/pipeline.json 是站牌,只能由使用者本人修改;"
            "AI 的檔案工具(Write / Edit / MultiEdit / NotebookEdit)不得寫入。\n"
            "     換站請由使用者自行修改 .dev/pipeline.json 的 current_stage。\n"
            % rel(path)) + STAGE_CARD_RESIDUAL


# 兩個 R11 述詞共用的末行:已知殘留寫在訊息上,不讓「擋到了」讀成「擋得住全部」。
STAGE_CARD_RESIDUAL = "     (腳本內寫入、git 清除指令、PowerShell 短別名等仍是已知缺口,不保證能擋。)"


def shell_stage_card_violation(command):
    """R11 的 Shell 類前哨述詞(票 158 C0-3):Bash / PowerShell 指令寫站牌 ⇒ `[R11]` 訊息,否則 None。

    目標取自 `_write_targets`,**不經過** R7 的許可前綴與 `.dev/` 許可目標 ——
    經過的話 W2(`.dev/` 許可)與 W3(許可前綴)會在這裡被放行。依序:

      (1) 直接命中   任一抽出目標(去引號,相對路徑以 `ROOT` 為基準,
                     與 `_resolves_inside_repo` 同一基準)是站牌。
      (2) 規則 (c)   目標看不出來,但指令字面含 `pipeline.json`(不分大小寫),
                     且 R7 會擋(含內嵌直譯器),或任一抽出目標的 basename 是
                     `pipeline.json`。basename **不先把 `\\` 換成 `/`** ——
                     POSIX 上 `.dev\\pipeline.json` 是另一個檔(同 `is_stage_card_path`)。

    讀取不擋:讀取指令抽不出寫入目標,R7 也不擋。從站牌複製出去會被誤擋,裁定接受。
    只由 `mode_hook` 呼叫;pre-commit 不判 R11(見 F-0017)。
    """
    if not command or not command.strip():
        return None
    targets, _unclear = _write_targets(command)
    paths = [t.strip().strip('"').strip("'") for t in targets if t is not None]
    for p in paths:
        if p and is_stage_card_path(os.path.join(ROOT, p)):
            return _shell_stage_card_message(
                "%s:.dev/pipeline.json 是站牌" % rel(os.path.join(ROOT, p)))
    if "pipeline.json" in command.lower():
        card_name = os.path.normcase("pipeline.json")
        if (bash_write_violation(command) is not None
                or any(os.path.normcase(os.path.basename(p)) == card_name for p in paths)):
            return _shell_stage_card_message(
                "無法確定目標,但指令涉及站牌(.dev/pipeline.json)")
    return None


def _shell_stage_card_message(head):
    return ("[R11] %s,只能由使用者本人修改;"
            "AI 不得用 Bash / PowerShell 指令寫入。\n"
            "     換站請由使用者自行修改 .dev/pipeline.json 的 current_stage。\n"
            % head) + STAGE_CARD_RESIDUAL


STAGE_DEF_SOURCES = ("worktree", "index")

# 提交時點的**來源提示**(票 133 批二 #8/#9;裁決 2026-09-22:**語意要求,非逐字**)。
#
# 必須同時說到三件事,用字自訂:
#   (1) 這次的站別定義取自 **index(暫存區)**
#   (2) 工作樹裡**尚未暫存**的定義修改**不影響本次提交**
#   (3) **不承諾** `git add` 之後就會通過
#
# **不為這句提示重跑工作樹判定**:它不讀工作樹、不比對兩版,所以它
# **不宣稱兩版一定不同** —— 只說明「這次判的是哪一份」。
# 重跑一次只為了產生一句話,會讓一次 `check()` 讀兩次定義,
# 而「一次判定一次讀取」是本次修法的另一半,兩者不能互相拆台。
#
# ⚠ **措辭上的一個坑**:不要寫成「不表示 `git add` 之後就會通過」——
# 那句話雖然是否定,卻仍然把「git add … 就 … 通過」整串放進訊息裡,
# 而**讀的人(以及任何比對承諾句型的檢查)分不出肯定與否定**。
# 所以這裡繞開那個句型,改說「取決於定義本身」。
STAGE_DEF_INDEX_NOTE = (
    "     本次站別定義取自**暫存區(index)**;工作樹裡尚未暫存的定義修改,"
    "不影響本次提交。\n"
    "     (這不表示兩版一定不同;暫存之後是否通過,仍取決於定義本身怎麼寫。)")


def with_stage_def_source(msg, at_commit):
    """提交時點的 R2/R3 擋下訊息,附上「這次的站別定義是從哪裡來的」。

    `msg` 為 None(放行)或非提交時點 -> 原樣回傳,**一個字不加**。
    寫入時點判的是工作樹,貼上這段話就是**說一句假話**
    (而假的訊息比沒有訊息貴 —— 它讓人去檢查一個根本沒問題的地方)。
    """
    if msg is None or not at_commit:
        return msg
    return msg + "\n" + STAGE_DEF_INDEX_NOTE


def load_stage_defs(source="worktree"):
    """讀唯讀定義檔。回傳 (stages, flow, err)。

    ## 來源綁**執行上下文**(票 133 批二 #8/#9,裁決 2026-09-22 採 B3)

      `source="worktree"`(**預設**)-> 讀工作樹那一份。
      `source="index"`             -> 讀 **index** 那一份(`git show :<rel>`)。

    **預設維持工作樹,所以其他呼叫端一個字都不必動** ——
    `stage_allows_src_write()`(`status` 的 authority 欄位,票 99)走的就是預設。
    這不是風格選擇,是量到的:無條件改讀 index 的候選(B2)會讓
    `stage_allows_src_write('research')` 由 `False` 變成 `True`,
    而那一行**沒有任何人動過**。只有 `check()` 按時點傳 `source`。

    ## fail-closed,而且**不退回工作樹**

    讀不到、格式壞掉、或沒有任何站宣告 `allows_src_write` 時,回 err 且 stages 為空
    —— 呼叫端一律不放行原始碼寫入。閘門壞掉時必須更嚴不能更鬆。

    **提交時點 index 那一份讀不到,不得改讀工作樹**:那是另一份東西
    (可能從未進歷史),退回去就是判錯對象,而且是往 fail-open 的方向錯
    —— 與 `staged_blob` 的 docstring 同一條判準。

    ## 不合法的 `source` **出聲,不靜默**

    打錯一個字若被靜默當成 worktree,提交時點就會悄悄改用工作樹那一份,
    **而本次修法要收掉的正是那件事** —— 靜默的 fallback 等於把修法自己關掉,
    且完全無聲。所以未知值回 err(fail-closed),不猜。
    """
    rel_def = STAGES_DEF_REL
    if source not in STAGE_DEF_SOURCES:
        return [], "", ("內部錯誤:未知的站別定義來源 %r(只接受 %s)"
                        % (source, " / ".join(STAGE_DEF_SOURCES)))
    try:
        import yaml
    except Exception as e:
        return [], "", "無法載入 yaml 套件(%s)" % e
    if source == "index":
        # **用 `STAGES_DEF_REL`,不用 `rel(STAGES_DEF)`** —— 理由寫在常數旁邊
        # (反算會吐出 `../../..` 逃逸路徑,而 `git show :../../..` 毫無意義)。
        text, why = staged_text(rel_def)
        if why is not None:
            return [], "", ("定義檔不在 index 裡:%s(%s)" % (rel_def, why))
        try:
            doc = yaml.safe_load(text)
        except Exception as e:
            return [], "", "index 的定義檔解析失敗:%s(%s)" % (rel_def, e)
    else:
        if not os.path.exists(STAGES_DEF):
            return [], "", "定義檔不存在:%s" % rel_def
        try:
            with io.open(STAGES_DEF, encoding="utf-8") as f:
                doc = yaml.safe_load(f)
        except Exception as e:
            return [], "", "定義檔解析失敗:%s(%s)" % (rel_def, e)
    if not isinstance(doc, dict) or not isinstance(doc.get("stages"), list) or not doc["stages"]:
        return [], "", "定義檔缺少有效的 stages 清單:%s" % rel_def
    stages = doc["stages"]
    if not all(isinstance(s, dict) and s.get("id") for s in stages):
        return [], "", "定義檔的 stages 項目缺少 id:%s" % rel_def
    if not any(s.get("allows_src_write") for s in stages):
        return [], "", "定義檔沒有任何站宣告 allows_src_write:%s" % rel_def
    flow = " -> ".join("/%s" % s["skill"] for s in stages if s.get("skill"))
    return stages, flow, None


UNREADABLE_STAGE = "__unreadable__"


def _declares_src_write(stage_def):
    """這一筆站定義有沒有宣告 `allows_src_write`。**判準的唯一字面在這裡。**

    抽成一個字的函式看起來像多餘,而它擋的是一種特定的漂移:
    原本同一個判準在 `check()` 裡有**兩個**寫法(一個 set comprehension、
    一個 `next(...)` 的條件),改其中一個不會讓另一個出聲。
    """
    return bool(isinstance(stage_def, dict) and stage_def.get("allows_src_write"))


def writable_stage_ids(stages):
    """這份定義裡,哪些站宣告了可寫原始碼。回傳 id 的集合。"""
    return {s.get("id") for s in stages if _declares_src_write(s)}


def stage_allows_src_write(stage_id):
    """這一站可以寫原始碼嗎。回傳 bool。**票 99 裁 A。**

    為什麼要有名字:consumer(票 99 的 `status`)要問這件事,而在此之前
    判準只 inline 在 `check()` 裡。沒有名字的話,問的人只有兩條路 ——
    拿候選路徑一條一條餵 `check()`(用「擋不擋」反推「能不能寫」),
    或**自己組一份判定**。後者會長出第二份判準,而兩份必然漂開(`F-058` 家族)。

    **`status` 只呼叫,不重述。** 這一句是票 99 的判準 2,而它需要一個可呼叫的東西
    才成立 —— 少了本函式,那句話就只是一句話。

    **fail-closed**:定義檔讀不到(`load_stage_defs()` 回 err)、或站名不在定義裡,
    一律 False。`pipeline.json` 是可被手改的執行期狀態,打錯一個字就會出現
    定義檔裡沒有的站名 —— **那時的正確答案是「不准寫」,不是「查無此站所以隨便」。**
    """
    stages, _flow, err = load_stage_defs()
    if err:
        return False
    return stage_id in writable_stage_ids(stages)


def parse_hook_payload(raw):
    """把 PreToolUse 的原始位元組解成 payload。**明確 utf-8,失敗就丟例外。**

    這不是接線,是**解碼 + 解析**,所以它有測試(tests/test_gate_boundaries.py)。
    先前被歸類為「進入點分派,不測」,而那條接線裡藏著整個系統最要命的一行:
    `json.load(sys.stdin)` 用平台預設編碼解 UTF-8 payload,中文路徑當場壞掉,
    例外被 `except: return 0` 吞成放行,前哨層整輪靜默失效(F-042)。

    **判準:進入點若包含解碼、解析、格式轉換,它就不是接線。**
    接線是把 A 傳給 B;一旦中間有轉換,它就是有行為的程式碼。
    """
    return json.loads(raw.decode("utf-8"))


def load_stage():
    """讀執行期狀態。current_stage 為權威欄位。

    讀不到時回 UNREADABLE_STAGE,**不回 "idle"**。
    回 idle 的話:寫入時 idle 不可寫 → 擋下(看起來沒問題),
    但**提交時 idle 是刻意放行的**(ADR 0005),於是 pipeline.json 壞掉或被刪,
    R2 在提交時就無條件通過。「不知道停在哪一站」不等於「停在 idle」。

    格式(票 158 C0-1,裁定 Q-E (a)):頂層不是物件、缺 `current_stage` 或它不是字串、
    `ticket_id` 存在卻不是字串也不是 null ⇒ 一律比照讀不到。空字串的 `ticket_id` 合法、
    原樣回傳;缺 `ticket_id` 視同 null。站名在不在 `stages[].id` 由 R2 判,不在這裡。
    """
    try:
        with io.open(PIPELINE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return UNREADABLE_STAGE, None
    if not isinstance(d, dict):
        return UNREADABLE_STAGE, None
    stage = d.get("current_stage")
    ticket = d.get("ticket_id")
    if not isinstance(stage, str) or not (ticket is None or isinstance(ticket, str)):
        return UNREADABLE_STAGE, None
    return stage, ticket


def load_feature():
    try:
        with io.open(PIPELINE, encoding="utf-8") as f:
            return json.load(f).get("feature")
    except Exception:
        return None


# 票住哪裡:兩個位置都算。**做事的是「已 commit」那個條件,不是資料夾名字。**
# 實測(票 24):agent-gates 的票在進版控的 docs/tickets/,而 .scratch/ 被 gitignore;
# 三個下游 repo 反而把 .scratch/ 進版控。同一個豁免位置,上游不受審查、下游受審查。
# 綁死任一邊都會在另一邊失效,而失效的方向是「找不到宣告 = 不豁免」——
# fail-closed,但擋的是做對事的人,那種規則最後會被整條關掉(F-031)。
TICKET_DIRS = (".scratch/%s/issues", "docs/tickets/%s")

_UNTESTED_PREFIX = "**Untested by decision:**"


def declared_untested(text):
    """從票的內容取出宣告的模組名。沒有宣告回 None。

    抽出來是因為前哨與提交兩條路徑都要解析它,而**原本各有一份副本** ——
    兩份會分岔,而分岔在豁免判定裡的後果是一邊放行一邊擋(ADR 0003)。
    """
    for line in text.splitlines():
        if line.startswith(_UNTESTED_PREFIX):
            raw = line.split(":**", 1)[1]
            return {m.strip() for m in raw.replace("、", ",").split(",") if m.strip()}
    return None


def head_blob(rel_path):
    """這支檔案**在 HEAD 的內容**(bytes)。不在 HEAD 或問不到回 None。

    「在不在 HEAD」與「內容是什麼」是同一次查詢,所以只有一個入口 ——
    `head_content_hash` 與豁免宣告的判定共用它,不各自呼叫一次 git(F-080)。

    parent 問不到時**再**問 submodule(見 `submodule_head_blob`)。順序是刻意的:
    一般路徑維持單次 git 呼叫,gitlink 才多付探測的錢。
    """
    try:
        out = subprocess.run(["git", "cat-file", "blob", "HEAD:" + rel_path],
                             cwd=ROOT, capture_output=True)
    except Exception:
        return None
    if out.returncode != 0:
        # 不在 HEAD(新建未提交)、gitlink 底下、或 git 不可用 —— 只有中間那種有救
        return submodule_head_blob(rel_path)
    return out.stdout


# git tree 的 mode 是**封閉集合**,所以用枚舉不用 pattern:
# 040000 目錄 / 100644 一般檔 / 100755 可執行檔 / 120000 symlink / 160000 gitlink。
# 「比對的漏是未知的,枚舉的漏是不存在的」(CLAUDE.md 常駐檢查項、F-087)。
GITLINK_MODE = "160000"


def is_gitlink(prefix):
    """HEAD 的樹裡,這個前綴是不是一格 submodule。問不到一律 False。

    判定看 **tree 的 mode**,不讀 `.gitmodules` —— mode 是 git 自己的權威,
    而 `.gitmodules` 可能缺席、可能過期,拿它當來源就是「以錯的來源決定可見範圍」。
    """
    try:
        out = subprocess.run(["git", "ls-tree", "HEAD", "--", prefix],
                             cwd=ROOT, capture_output=True)
    except Exception:
        return False
    if out.returncode != 0:
        return False
    line = out.stdout.decode("utf-8", "replace").strip()
    return line.split(" ", 1)[0] == GITLINK_MODE if line else False


def submodule_head_blob(rel_path):
    """路徑落在 gitlink 底下時,改問**那個 submodule 自己的 HEAD**。讀不到回 None。

    parent 的樹在 gitlink 那一格存的是一個 commit id,不是子樹,所以
    `git cat-file blob HEAD:sub/foo.py` 一律 fatal。於是 `head_content_hash` 回 None,
    而 R3 的兩個合格出口(`impl_exists is False` / `impl_hash == head`)
    對 submodule 底下的**既有檔案**同時走不到 —— 永遠不合格,而唯一出口
    legacy 清單只減不增且入場券綁 parent 的樹,等於沒有出口(票 41、F-088)。

    這個缺席**完全無聲**:「gitlink 讀不到」與「新建未提交」在 `head_blob` 裡
    共用同一個回傳值 None,所以規則看起來還在,實際上對整個 submodule 失效。

    **委派的錨點是 submodule 的 HEAD,不是 parent 記錄的那個 gitlink sha。**
    紅燈紀錄的 impl_hash 取自工作樹,而工作樹跟著 submodule 的 HEAD 走;
    parent 的指標只在有人 bump 時才動,拿它當錨會讓「submodule 內已提交、
    parent 還沒 bump」這個最常見的中間狀態永遠對不上。

    **委派之後仍讀不到 -> None -> 呼叫端照舊當作不合格。** 這條路徑是「多開一條
    讀取管道」,而多開一條管道最便宜的寫法就是失敗時放行 —— 那會把一個
    「永遠擋」的缺陷換成「永遠放行」的缺陷,後者測試全綠、訊息什麼都不說。
    """
    parts = rel_path.replace("\\", "/").split("/")
    for i in range(1, len(parts)):                   # 前綴由近而遠,巢狀 submodule 取最外層
        if not is_gitlink("/".join(parts[:i])):
            continue
        sub = os.path.join(ROOT, *parts[:i])
        try:
            out = subprocess.run(["git", "-C", sub, "cat-file", "blob",
                                  "HEAD:" + "/".join(parts[i:])],
                                 cwd=ROOT, capture_output=True)
        except Exception:
            return None
        return out.stdout if out.returncode == 0 else None
    return None


def committed_declaration(rel_path):
    """票**在 HEAD 的那一版**宣告了哪些模組。票不在 HEAD 回 None。

    **讀的是已提交的內容,不是工作樹的內容。** 兩者的差別就是這條規則的全部:
    工作樹的檔案是代理人在被擋當下造得出來的,HEAD 的內容不是
    (要改它得產生一個 commit,而 commit 會出現在 diff、review 與 clone 裡)。

    只驗「路徑有沒有被 commit 過」不夠 —— 那樣可以先 commit 一張空票,
    再把宣告加在工作樹上。**條件是「這一行宣告已經在 HEAD 裡」。**
    """
    raw = head_blob(rel_path)
    if raw is None:
        return None
    return declared_untested(raw.decode("utf-8", "replace"))


def ticket_untested_modules(feature, ticket_id):
    """讀票裡「**Untested by decision:**」宣告的模組名。

    豁免不是 gate.py 自己開的後門 —— 它去讀一個**前一站產物裡已經存在的決定**。
    要新增豁免必須回頭改票,那是看得見、會被審查的動作。

    **「看得見」的定義是「已經 commit」,不是「檔案存在」**(票 24)。
    原本用 `os.path.exists()`,於是被擋住的當下建一個檔、寫一行宣告,豁免就到手 ——
    不會出現在任何 diff、任何 review、任何 clone 裡。理由與實作對不上。
    改成綁 HEAD 之後,那條路要先產生一個 commit,而那正是「會被審查」的意思。
    形狀抄 `check_legacy_list`(綁 go-live 樹),理由同一個:**無法自我服務**。

    宣告不存在、或票還沒 commit = 不豁免(fail-closed)。

    **票檔是 `.md`。這一層是判定(發 R3 豁免),範圍不得寬於
    `status._find_ticket_file` / `mcp_server._ticket_path` 那兩份 ——
    寬了就等於讓票目錄裡任何一個 `<號>-` 開頭的檔案都能發豁免。**

    票目錄住在 `docs/`(非原始碼,任何站別都寫得動),所以少了副檔名這一格,
    「新建一個 `<號>-x.txt` + 一行宣告 + commit」就能拿到豁免 ——
    而 `sorted()` 讓 `.txt` 排在真票之前,連**蓋掉真票**都做得到
    (票 114 實測:`114-a.txt` 勝過 `114-c.md`)。**那是豁免可被自助**,
    正是 `check_legacy_list` 綁 go-live 樹要防的同一件事。

    三份行為一致由 `tests/test_ticket_path_parity.py` 釘住(綁行為,不綁字面);
    「票目錄裡不得有 `<號>-` 開頭的非 `.md` 檔」由
    `tests/test_ticket_dirs_are_md_only.py` 守著 —— 少了它,一個
    `<號>-x.txt` 會變成**沒有人看的東西**。
    """
    if not feature or not ticket_id:
        return set(), None
    for tmpl in TICKET_DIRS:
        d = tmpl % feature
        abs_d = os.path.join(ROOT, d.replace("/", os.sep))
        if not os.path.isdir(abs_d):
            continue
        for name in sorted(os.listdir(abs_d)):
            # **前綴要帶邊界**(票 77,由票 111 落地):比的是 `<號>-`,不是 `<號>`。
            # 裸前綴下 `ticket_id="1"` 命中 `10-*.md`、`"0"` 命中 `01-*.md`,
            # 於是**別張票**已 commit 的 `Untested by decision` 宣告豁免掉當前票的 R3。
            # `status.py` 與 `mcp_server.py` 的同一件事早就修成這樣,而這一份
            # ——**權威層那一份**—— 被留在原地,還被寫進另一支的 docstring 當成知情
            # (F-085 的知情版:修好一個命中之後沒找同類)。
            #
            # ⚠ **補零不在這一層**:`"1"` 回 None 是正確行為。補零是呼叫者對
            # 本 repo 命名慣例的知識,下游不見得補零,埋進來會在別的 repo 出錯。
            #
            # **`.md` 過濾是票 114 刀三加的**,理由在 docstring:這一層是判定,
            # 範圍不得寬於 status / mcp 那兩份。加它是 fail-closed
            # (最壞 = 誤擋,人會回報);不加是 fail-open(靜默發豁免)。
            if not (name.startswith(str(ticket_id) + "-")
                    and name.endswith(".md")):
                continue
            rel = "%s/%s" % (d, name)
            mods = committed_declaration(rel)
            # 票在磁碟上但不在 HEAD、或在 HEAD 但沒有宣告 —— 兩者都不豁免。
            # 仍然回傳票的路徑,訊息才說得出「看的是哪一張票」。
            return (mods or set()), rel
    return set(), None


def logged_exemption_backed(rel_path, base):
    """commit 時 ticket_id 已清空(一輪做完站別會往前走),改查豁免紀錄。

    但**不採信紀錄本身** —— 回頭打開它指名的票,確認那張票真的列了這個模組。
    紀錄只是索引,票才是決定。這樣偽造一行紀錄沒有用,票對不上就擋。

    **票也必須在 HEAD 裡**(票 24)。只修前哨那一半沒有用 ——
    留著這一半就是留一條繞道:在被擋當下造一張票、再讓提交時來認它。
    豁免的兩個時點要綁同一個條件,否則鬆的那一邊定義了整條規則。
    """
    # **用 `EXEMPTION_LOG`,不自己組 `ROOT` 相對路徑**(票 133 #12,裁決 2026-09-23)。
    #
    # 原本這裡是 `os.path.join(ROOT, ".dev", "gate-exemptions.jsonl")` ——
    # 同一份帳本因此有**兩個可寫的位置**:寫入端走 `EXEMPTION_LOG`,
    # 讀取端自己組一份。兩者一旦不同步,**隔離只擋得住其中一半**。
    #
    # 實測(2026-09-22 插樁全套):44 個測試節點會走到本函式,其中 **12 個
    # 沒有 patch `ROOT`** ⇒ 讀到的是**真帳本**,而 conftest 的 autouse 隔離
    # fixture 換掉的正是 `EXEMPTION_LOG` —— 那一層對本函式**完全沒有作用**。
    # 那 12 個當時都回 `False`,但那是**資料碰巧如此**(本 repo 帳本裡沒有任何
    # `ticket-declared` 紀錄),**不是隔離生效**。
    #
    # **同一個事實只留一個可寫的位置** —— 與 `FRICTION_LOG_REL` /
    # `LEGACY_LIST_REL` 那組是同一條判準,只是這裡要收的是「絕對路徑」那一份。
    log = EXEMPTION_LOG
    if not os.path.exists(log):
        return False
    for lineno, raw in enumerate(io.open(log, encoding="utf-8"), 1):
        line = raw.strip()
        if not line:
            continue        # 空行不算 malformed(票 167 裁決 ②)
        # 票 167:malformed record(解析失敗,或解析結果不是物件)⇒ fail-closed。
        # 原本這裡是 `except Exception: continue` —— 壞行被當成「沒有這一筆」,
        # 而 `null` / 數字 / 字串解析得了、在下一行 `rec.get` 才炸成 traceback。
        # 兩種都不是判定:一份讀不完整的帳本,答不了「有沒有這一筆豁免」。
        try:
            rec = json.loads(line)
        except Exception as e:
            _ledger_malformed(log, lineno, raw, u"解析失敗(%s)" % type(e).__name__)
        if not isinstance(rec, dict):
            _ledger_malformed(log, lineno, raw, u"非物件(%s)" % type(rec).__name__)
        if rec.get("file") != rel_path or rec.get("module") != base:
            continue
        mods = committed_declaration(rec.get("declared_in") or "")
        if mods and base in mods:
            return True
    return False


# ── friction log 的位置:**相對路徑是單一來源**,絕對路徑由它長出來 ────────
#
# 票 133 批一 ① 的一個實測缺陷,寫在這裡免得下一個人再踩:
# R9 改讀 index 之後需要一個**repo 根相對**的路徑交給 `git show :<path>`,
# 而第一版是用 `rel(FRICTION_LOG)` 算出來的 —— **那是錯的**。
#
# `rel()` 用的是**當下的** `ROOT`,而 `FRICTION_LOG` 是 **import 時**就凍結的絕對路徑。
# 兩者一旦不同步(測試 `monkeypatch.setattr(gate, "ROOT", tmp)` 只換其中一個),
# `rel()` 會吐出一條 `../../../../..` 的逃逸路徑,而 `git show :../../..` 毫無意義。
# 實測長相:`:../../../../../../../../projects/agent-gates/docs/agents/friction-log.md`。
#
# **判準**:要交給 git 的相對路徑,不得從一個絕對路徑「反算」回來 ——
# 反算的結果取決於兩個可以各自漂移的東西。**讓相對的那一份當來源,絕對的那一份長出來。**
FRICTION_LOG_REL = "docs/agents/friction-log.md"
FRICTION_LOG = os.path.join(ROOT, *FRICTION_LOG_REL.split("/"))

# 發號用的標題行:`## F-123 …`、`## TSI-038 …`。
# **前綴必須是字母、號碼必須緊接在 `## ` 之後** —— 這兩個條件一起,
# 把「發一個號」與「提到一個號」分開:
#   `## F-118 甲`                 -> 發號,算
#   `## 併記於 F-118(…):乙`      -> 提到,不算(號碼不在開頭)
#   `見 F-005 與 F-005 的討論`     -> 提到,不算(不是 `## ` 開頭)
# 本檔自己就有一段 `## 併記於 F-118(…)`,它刻意寫成這樣正是為了不被本條誤判。
_FRICTION_HEADING = re.compile(r"^##\s+([A-Za-z]+-\d+)(?:\s|$|[^\w-])")


def check_friction_numbers(path=None, cwd=None):
    """權威層規則(票 83):同一份 friction log 裡不得有兩個相同的號。

    **它已經撞過一次**(2026-08-26):兩個視窗各發了一個 `F-122`,
    兩次都經過 pre-commit、兩次都綠。抓到它靠的是有人為了發下一個號去查最大號,
    順手看到重複 —— **下一次沒有人去查最大號時,它不會被發現。**

    ## 為什麼這一條適合進權威層(判準寫死,免得被拿去論證別的)

    **零誤報**(兩個一樣的號就是撞號,沒有灰色地帶)、
    **零判斷**(不必理解那兩則寫了什麼)、**極便宜**(一次掃描 + 一個 dict)。

    對照:stale status 偵測器**不該**用同一個理由進權威層 —— 它要判
    「票面說的與實際做的一不一致」,而「實際做了什麼」本身要**推論**,
    **推論會錯,而錯在權威層等於擋住做對事的人**,那種規則最後會被整條關掉。

    > **進權威層的門檻不是「重要」,是「零誤報 + 零判斷 + 便宜」。**

    ## 範圍:只查重複

    **不查連號** —— 缺號合法(後到者改號會留下空洞,見發號規則第 4 節)。
    **不查格式**、**不查跨 repo**(下游用自己的前綴,`TSI-001` 與 `F-001`
    是不同的字串,天然不衝突)。**一條檢查一件事** ——
    混進一個會誤報的子判定,整條的可信度就跟著它走。

    **fail-closed**:讀不到一律當違規,不當作乾淨。

    ## 權威輸入是 **index**,不是工作樹(票 133 批一 ①)

    R9 的命題是「同一份 friction log 裡不得有兩個相同的號」,而**那一份**指的是
    **要進歷史的那一份** —— 進歷史的是 index。舊版讀工作樹,於是
    `git add <撞號版>` 之後把工作樹改乾淨,R9 綠、撞號進歷史,**零告警**。

    **答案不是從「別格也是 index」推出來的**:R9 判的對象就是那個檔案本身,
    而那個檔案會被這次 commit 帶走 ⇒ index 是它唯一正確的對象。
    (對照:前哨的 `content_after_edit` 那條路正確對象**不是** index ——
    票 133 的三分類,以及那條硬限制「共用一個讀取函式不等於共用一個正確對象」。)

    ## 來源綁**執行上下文**,不綁函式

      `path` 給了   -> 讀**那個檔**(工作樹)。明確指定一個檔的診斷/測試入口,
                      既有 20+ 條測試靠它餵語料。**行為一個字沒動。**
      `path` 沒給   -> 讀**這個 repo 要提交的那一份**(index),`cwd` 供測試指定 repo。

    `mode_pre_commit` 走的是後者,而且**呼叫寫法沒變**(`check_friction_numbers()`)
    —— 所以 `test_the_rule_is_actually_invoked_at_the_authoritative_layer`
    那條「規則真的被接上」的斷言仍然守得住它要守的東西。

    ⚠ **`splitlines()` 兩條路共用**:blob 是 LF、工作樹可能是 CRLF,
    而 `_FRICTION_HEADING` 錨在行首,尾巴那個 `\\r` 不影響比對。
    **刻意不在這裡改行尾處理**(那是票 121 的範圍)—— 兩條路用同一個切法,
    差異就不會從切法進來。
    """
    target = path or FRICTION_LOG
    if path is None:
        # **用 `FRICTION_LOG_REL`,不用 `rel(FRICTION_LOG)`** —— 理由寫在
        # `FRICTION_LOG_REL` 的定義旁邊(反算會吐出 `../../..` 逃逸路徑)。
        rel_target = FRICTION_LOG_REL
        text, why = staged_text(rel_target, cwd=cwd)
        if why is not None:
            # **不退回工作樹**(`staged_blob` 的 docstring 逐字要求)。
            # 但**方向對不代表訊息對**:只說「讀不到」會讓人去找一個
            # 不存在的損壞檔案,而這裡沒被滿足的前提是「它要在 index 裡」。
            # 訊息要指向那個前提(票 13),所以直接寫出 `git add`。
            return ["[R9/fail-closed] %s:%s\n"
                    "     R9 判的是**要進這次 commit 的那一份**,所以讀 index 不讀工作樹。\n"
                    "     它不在 index 裡 ⇒ 這個問題沒有答案,而沒有答案不等於乾淨。\n"
                    "     修法:`git add %s`(新裝的 repo 第一次提交就是這個狀態)。\n"
                    "     **不退回工作樹** —— 那是另一份東西,退回去就是判錯對象。"
                    % (rel_target, why, rel_target)]
        lines = text.splitlines()
    else:
        try:
            with io.open(target, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except Exception as e:
            return ["[R9] 讀不到 friction log(%s):%s\n"
                    "     讀不到一律當違規,不當作乾淨 —— 一份掃不到的清單給不出綠燈。"
                    % (rel(target), e)]
    seen = {}
    dupes = {}
    for lineno, line in enumerate(lines, 1):
        m = _FRICTION_HEADING.match(line)
        if not m:
            continue
        num = m.group(1)
        if num in seen:
            dupes.setdefault(num, [seen[num]]).append(lineno)
        else:
            seen[num] = lineno
    out = []
    for num in sorted(dupes):
        at = "、".join("第 %d 行" % n for n in dupes[num])
        out.append(
            "[R9] %s 裡的 %s 發了兩次以上(%s)。\n"
            "     處置照發號規則第 4 節:**後到者改號**(以 commit 順序為準),\n"
            "     原號留痕、引用一併改指。原號不回收。\n"
            "     缺號是合法的,所以改號留下的空洞不必補。"
            % (rel(target), num, at))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# legacy 清單的**入場資格判定** —— R6 與 R3 共用這三支(票 133 批二 #10,選項 D)
#
# 判準只有一句:**這一筆要在清單自己所載的 go-live 樹裡。**
# 它在這裡寫**一次**;R6(驗整份清單)與 R3(發豁免前驗那一筆)都呼叫同一支,
# 所以不會有第二份判準,也就不會漂移 —— 票 114「三件事兩個來源」那一族的解法。
# ─────────────────────────────────────────────────────────────────────────────

def _git_object_exists(spec, cwd=None):
    """`git cat-file -e <spec>` 的**三態**回答。

    | 回傳 | 意思 |
    |---|---|
    | `(True, None)` | 在 |
    | `(False, None)` | **不在** —— git 答得出來,而答案是「沒有」 |
    | `(None, 理由)` | **問不動** —— git 根本跑不起來 |

    ⚠ **「不在」與「問不動」是兩件事。** 票 55 逐字記過把它們折成一句話的代價:
    訊息會**主動把人推向刪清單條目**,而刪完仍然紅,於是他會繼續刪。

    **必須解包** —— `(False, None)` 在 `if` 裡**是真的**(票 13 C)。
    """
    try:
        rc = subprocess.call(["git", "cat-file", "-e", spec], cwd=cwd or ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except Exception as e:
        return None, "%s" % e
    return (rc == 0), None


def legacy_baseline_present(go_live, cwd=None):
    """go-live 基準那個 **commit** 在不在這個 repo?回 `(bool, 問不動的理由或 None)`。

    **呼叫端要先問這一道再逐條驗**(票 55 的順序,原地不動):否則
    「那棵樹整個不在」會被報成「這一筆是後來手加的」,而兩者的修法完全相反。

    ⚠ 非 git 目錄底下 `git cat-file` **不會拋例外**,它是正常地回非零 ⇒
    那裡拿到的是 `(False, None)`,也就是「基準不在場」——
    對 R3 而言那仍然是**驗不了**,不是「這一筆不合法」。
    """
    ok, why = _git_object_exists("%s^{commit}" % go_live, cwd=cwd)
    if why is not None:
        return False, why
    return ok, None


def legacy_entry_in_baseline(entry, go_live, cwd=None):
    """**逐條入場資格 —— 全庫只有這一份判準。** 這一筆在不在 go-live 那棵樹裡?

    三態同 `_git_object_exists`。**R6 與 R3 呼叫的是同一支。**
    呼叫端要自己先確認基準在場(`legacy_baseline_present`),
    否則分不出「不在樹裡」與「那棵樹根本不在」。
    """
    return _git_object_exists("%s:%s" % (go_live, entry), cwd=cwd)


def check_legacy_list(path=None, cwd=None):
    """權威層規則:凍結清單裡每一筆都必須在 LEGACY_GO_LIVE 的樹裡。

    沒有這條的話,清單檔本身落在 .agents/(非原始碼)、沒有任何規則守它,
    被 R3 擋下的人只要在末尾加一行就豁免到手 —— 完全不必碰 git 歷史,
    而「無法自我服務」正是選這個設計的**唯一**理由。
    「有一條測試會抓到」不算守住:沒有機制強制那條測試被跑。

    與 R4/R5 同構,回傳違規訊息串列。**fail-closed**:清單讀不到算違規。

    ## 權威輸入是 **index**,不是工作樹(票 133 批一 ④)

    R6 的命題是「凍結清單裡每一筆都必須在 go-live 的樹裡」,而**那份清單**指的是
    **要進歷史的那一份** —— 進歷史的是 index。舊版讀工作樹,於是
    `git add <偷渡了一筆的版本>` 之後把工作樹改回乾淨,R6 綠、那一筆進歷史,
    而它是一個**永久的 R3 豁免**。

    **答案不是從「R1 / R8 / R9 也是 index」推出來的**:R6 判的對象就是那個清單檔本身,
    而那個檔會被這次 commit 帶走 ⇒ index 是它唯一正確的對象。

    ⚠ **兩個讀取點【一次讀完】** —— `lines` 讀一次,sha 與條目都從它長出來。
    分開呼叫 `read_go_live()` 與 `legacy_no_redlight()` 的話,只換一支就會混搭出
    「A 版的 sha × B 版的條目」,而那份清單誰都沒寫過。守它的是
    `test_r6_reports_a_sha_and_an_entry_from_the_same_list`。
    """
    lines, why = _legacy_list_lines(path, cwd)
    if why is not None:
        if path is not None:
            # 明確指定一個檔卻讀不到 —— 訊息與行為與修法前相同。
            return ["[R6] 找不到豁免清單 %s —— 讀不到一律當違規,不當作乾淨。"
                    % rel(path)]
        # **不退回工作樹**(`staged_blob` 的 docstring 逐字要求)。
        # 訊息要指向那個沒被滿足的前提(票 13),而**不得沿用「清單只減不增」那一句**
        # —— 票 55 記過:那句話會把人推去刪一份本來正確的清單,而刪完 R6 仍然紅。
        return ["[R6/fail-closed] %s:%s\n"
                "     R6 判的是**要進這次 commit 的那一份**清單,所以讀 index "
                "不讀工作樹。\n"
                "     它不在 index 裡 ⇒ 「清單裡每一筆是不是都在 go-live 的樹裡」"
                "這個問題沒有答案,\n"
                "     而沒有答案不等於答案是「沒問題」。\n"
                "     修法:`git add %s`。\n"
                "     **不退回工作樹** —— 那是另一份東西,退回去就是判錯對象。"
                % (LEGACY_LIST_REL, why, LEGACY_LIST_REL)]
    go_live = _go_live_from_lines(lines)
    if not go_live:
        return ["[R6] %s 沒有 go-live sha(第一行應為 `# go-live: <sha>`)。\n"
                "     讀不到基準點就無從驗證清單 —— 不是「沒基準所以都算過」。"
                % (rel(path) if path is not None else LEGACY_LIST_REL)]
    # ── 先驗**那個 commit 在不在**,再逐條驗路徑(票 55)────────────────────
    #
    # `git cat-file -e <go-live>:<path>` 的**非零退出碼有兩種原因**,
    # 而這個迴圈原本把它們折成一句話:
    #
    #   ① 路徑不在那棵樹裡        -> 真違規
    #   ② 那個 commit 不在這個 repo -> 環境問題(淺層 clone / 歷史被改寫)
    #
    # ② 被說成 ① 的代價不是「訊息不精確」:舊訊息會**主動把人推向刪清單條目**
    # —— 刪掉之後一份本來正確的清單被改壞,而 R6 **仍然紅**(樹還是不在),
    # 於是人會繼續刪,直到清單空掉,而它從頭到尾都是對的。
    #
    # **fail-closed 保證的是「擋不擋」,不是「為什麼擋」——
    # 而人是照理由行動的,不是照擋不擋行動的。**
    #
    # 這個缺陷**本機結構上碰不到**(本機的 clone 一直是完整的),
    # 所以它只會在**別人的環境**裡出現 —— 而那個人手上沒有這份紀錄。
    # **走共用的那一支**(票 133 批二 #10 條件 1)—— R3 的入場資格用的是同一顆判準。
    # 訊息與行為一個字都沒動,換的只有「誰去問 git」。
    present, why = legacy_baseline_present(go_live)
    if why is not None:
        return ["[R6] 無法查驗豁免清單(%s)—— 查不動一律當違規。" % why]
    if not present:
        # **仍然 fail-closed** —— 判不了就擋。變的只有理由。
        return ["[R6] 機制上線 commit %s 不在這個 repo —— 檢查是否淺層 clone\n"
                "     (git fetch --unshallow)或歷史被改寫;在確認之前 R6 無法判定,\n"
                "     本次 commit 擋下。\n"
                "     **這不是清單的問題,不要刪清單裡的條目** —— 刪了 R6 照樣紅。"
                % go_live]

    out = []
    # **從同一份 `lines` 長出來** —— 不是再呼叫一次 `legacy_no_redlight()`。
    # 再呼叫一次就是再讀一次,而兩次讀取之間來源可以不一致(見本函式 docstring)。
    for p in sorted(_entries_from_lines(lines)):
        # **同一支判準**(見 `legacy_entry_in_baseline`)—— R3 發豁免前問的是它,
        # R6 驗整份清單問的也是它。判準只有一份,所以兩邊不會漂移。
        in_tree, why = legacy_entry_in_baseline(p, go_live)
        if why is not None:
            return ["[R6] 無法查驗豁免清單(%s)—— 查不動一律當違規。" % why]
        if not in_tree:
            # commit 已經確認在場,所以走到這裡的非零**只剩一種原因** ——
            # 原訊息在這條路徑上是對的,票 55 明訂**一字不改**。
            out.append("[R6] %s 不在機制上線 commit %s 的樹裡,不得列入紅燈豁免清單。\n"
                       "     清單只減不增:新檔案要走紅燈,不是往豁免名單裡加。"
                       % (p, go_live[:7]))
    return out


_REDLIGHT_MOD = []


def _redlight():
    """載入同目錄的 redlight.py。**用路徑載入,不用 `import redlight`。**

    gate.py 被測試以 spec_from_file_location 載入時,`.claude/hooks/` 不在
    sys.path 上,`import redlight` 會 ImportError —— 而那個失敗會讓
    head_content_hash 一律回 None,於是既有檔案那條路徑**永遠不合格**,
    規則看起來還在、實際上退回修改前的行為。靜默,而且測試環境與正式環境不同調。
    """
    if _REDLIGHT_MOD:
        return _REDLIGHT_MOD[0]
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "redlight.py")
    spec = importlib.util.spec_from_file_location("_redlight_for_gate", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _REDLIGHT_MOD.append(mod)
    return mod


def head_content_hash(rel_path):
    """這支檔案**在 HEAD 的內容**的雜湊。不在 HEAD 或問不到時回 None。

    錨定 HEAD 而不是磁碟現況,是因為判準必須**時點不變**:
    前哨評估時檔案還沒被寫,提交時已經被寫 —— 拿磁碟現況當錨,同一條紀錄
    在兩個時點會得到相反的答案,而權威層比前哨鬆就是缺陷(F-017 的形狀)。
    HEAD 在這兩個時點都沒動。

    回 None 一律由呼叫端當作「不合格」處理(fail-closed),不區分
    「不在 HEAD」與「git 壞掉」—— 兩者都代表這個問題沒有答案。
    """
    raw = head_blob(rel_path)            # 取 HEAD 內容只有一個入口(F-080)
    if raw is None:
        return None
    try:
        return _redlight().content_hash(raw)          # 雜湊定義只有一份(F-058)
    except Exception:
        return None


def _git_out(*args):
    """在 `ROOT` 跑 git,回 stdout 字串;rc 非 0 或任何例外回 None(= 問不動)。"""
    try:
        out = subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout.decode("utf-8", "replace")


def _under_gitlink(rel_path):
    """`rel_path` 在 HEAD 的樹裡是否落在某一格 gitlink 底下。三態:True / False / None。

    與 `is_gitlink` 問同一件事,差別只在失敗的方向:`is_gitlink` 問不到回 False
    (那邊的呼叫端拿 False 當「不委派」,不會因此放行);這裡的 False 會被拿去
    **證明不在 HEAD**,所以問不到、解析不了一律回 None —— 不得把「查詢失敗」
    當成「沒有子模組」。mode 是封閉集合,不認得的 mode 也算解析不了(F-087)。
    """
    parts = rel_path.split("/")
    for i in range(1, len(parts)):
        prefix = "/".join(parts[:i])
        out = _git_out("ls-tree", "-z", "HEAD", "--", prefix)
        if out is None:
            return None
        entries = [e for e in out.split("\0") if e]
        if not entries:
            return False                 # 這一層前綴不在樹裡,更深的也不會在
        if len(entries) != 1 or "\t" not in entries[0]:
            return None
        meta, path = entries[0].split("\t", 1)
        if path != prefix:
            return None
        mode = meta.split(" ", 1)[0]
        if mode == GITLINK_MODE:
            return True
        if mode == "040000":
            continue
        if mode in ("100644", "100755", "120000"):
            return False                 # 前綴是檔案,底下不可能有東西
        return None
    return False


def _impl_absent_from_head(impl_rel, head):
    """票 160 (b′):`impl_rel` 是否**確定不在** HEAD。只有 True 才能走 not-found 出口。

    三態收斂成「確定不在 ⇒ True,其他(確定在 / 問不動)⇒ False」:
      - `impl_rel` 為 None ⇒ 問不動。
      - `ROOT` 不是工作樹、HEAD 尚未指向存在的 commit、git 失敗 ⇒ 問不動。
        **「不是 git」要另外判**:`_git_object_exists` 在非 git 目錄回 `(False, None)`
        (它自己的 docstring 寫明),只靠它的話「不是 git」會被當成「確定不在」而放行。
        全新 repo(HEAD 未誕生)也算問不動 ⇒ 擋(Jeff 2026-10-22 裁定);代價是
        全新 repo 要先 commit 一個初始版本,才能寫第一支 Python 實作。
        這裡不分辨「全新」與「壞掉」 —— 兩者都擋。
      - git 找到的工作樹根目錄不是 `ROOT` 本身(例如往父目錄找到別的 repo)⇒ 問不動。
      - `head`(HEAD 內容雜湊)有值 ⇒ 確定在,交給 HEAD 雜湊出口。
      - 落在 gitlink 底下而拿不到其 HEAD 內容 ⇒ 問不動,不另外去問子模組;
        gitlink 清單取不到也算問不動。HEAD 雜湊出口照舊保留 —— 不是「gitlink 底下一律擋」。
      - 只有 `_git_object_exists` 正面答 `(False, None)`、且不在 gitlink 底下 ⇒ 確定不在。
    """
    if impl_rel is None:
        return False
    if not (_git_out("rev-parse", "--verify", "-q", "HEAD^{commit}") or "").strip():
        return False
    top = (_git_out("rev-parse", "--show-toplevel") or "").strip()
    if not top:
        return False
    try:
        same_root = (os.path.normcase(os.path.realpath(top))
                     == os.path.normcase(os.path.realpath(ROOT)))
    except Exception:
        return False
    if not same_root:
        return False
    if head is not None:
        return False                     # 確定在
    rel_path = impl_rel.replace("\\", "/")
    exists, why = _git_object_exists("HEAD:" + rel_path, cwd=ROOT)
    if exists is not False or why is not None:
        return False                     # 在卻拿不到雜湊,或問不動
    return _under_gitlink(rel_path) is False


def redlight_missing(base, also_accept=(), impl_rel=None, ticket=None, lang=None):
    """R3 的另一半:這個模組的測試曾經在**這次的實作寫之前**紅過嗎?

    also_accept:同樣算數的測試檔位置(`check()` 傳的是 `test_candidates()` 那一組)。
    兩半必須接受同一組位置 —— 只認 tests/ 的話,pkg/foo.py 配 pkg/test_foo.py
    會通過前半、卡死後半,而且沒有任何合法解法。

    `lang`(票 152 D4 / D5):`None` 或 `R3_PYTHON` ⇒ Python 既有行為,一個字不變 ——
    Python 第一條候選(`tests/test_<base>.py`)恆在接受集合內,呼叫端沒傳也一樣。
    **本函式不再寫死那個樣板**,第一條候選由 `test_candidates()` 給(AC-B12)。
    Kotlin / Dart ⇒ 接受集合**只來自** `also_accept`,而且紀錄的 `impl_file`
    必須等於 `impl_rel`(D5):同名測試檔可能對應別支同名實作,不比對就會互相解鎖。
    Python 紀錄**不比對** `impl_file`(K3:`find_implementation` 取第一個同名檔,
    立刻要求相等可能誤擋既有 Python repo)。

    回 None 表示有合格紀錄;回訊息表示沒有 —— 呼叫端據此擋下。

    **判定的對象是「實作」,不是「檔案」。** 原本只認 `impl_exists is False`,
    那量的是「這個**檔案**當時存不存在」。新檔案兩者重合,既有檔案永遠分岔:
    檔案還在就永遠產不出那種紀錄,於是每一支既有 .py 的紅燈先行**在機制上
    寫不出來**,唯一出口是 legacy 豁免清單 —— 也就是把 R3 從最需要它的檔案上
    整條移開。這與 F-046 是同一個形狀(fail-closed 的方向對了,判定的對象錯了)。

    合格紀錄 = 紅燈 **且** 屬於當前這張票 **且**(實作當時不存在
    **或** 紅燈是對著這支檔案在 HEAD 的內容發生的)。

      - 票號:每張票要有自己的紅燈。少了它,一筆舊紅燈只要該檔案之後沒被提交過
        就永久解鎖後續每一次修改 —— 方向會從「永遠不合格」翻成「永遠合格」。
      - HEAD 雜湊:證明紅燈發生在改動**之前**。先寫實作再補跑紅燈的話,
        那筆紀錄的 impl_hash 是改動後的內容,對不上 HEAD,擋 ——
        這是本判準唯一可能被自我服務的路徑,而它被關住了。

    `ticket` 為 None 時**不比對票號**(提交時票號已清空,見 RULE_DIVERGENCE["R3"])。
    此時 HEAD 雜湊這一半照常成立,實質保證不變,少的只是票號歸屬。

    判準仍然不比較任何時間戳。

    **全程 fail-closed**:紀錄檔不存在、讀不動、格式不對、欄位缺漏,一律當作沒有紀錄。
    讀不到就放行是 F-001 的形狀,在這裡不重演。
    """
    python = lang in (None, R3_PYTHON)
    accept = [p.replace("\\", "/") for p in also_accept]
    if python:
        accept = test_candidates(base + ".py", R3_PYTHON)[:1] + accept
    wanted = set(accept)
    want = accept[0] if accept else "(無候選測試檔)"
    if not os.path.exists(RUN_LOG):
        return ("找不到紅燈紀錄檔 %s —— 無法證明測試曾經紅過。\n"
                "     跑一次測試讓紀錄長出來;讀不到紀錄一律不放行。"
                % rel(RUN_LOG))

    # 只算一次:HEAD 內容與這一輪的每一筆紀錄比對,與紀錄無關。
    head = head_content_hash(impl_rel) if impl_rel else None
    # 票 160 (b′):Python 的 not-found 出口只放行「確定不在 HEAD」的實作,
    # 理由與三態見 `_impl_absent_from_head`。同樣只算一次。
    absent = _impl_absent_from_head(impl_rel, head) if python else False

    saw_any = False
    saw_ticket_mismatch = False
    saw_impl_mismatch = False
    try:
        for line in io.open(RUN_LOG, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)          # 壞行 -> 例外 -> fail-closed
            if rec.get("test_file") not in wanted:
                continue
            saw_any = True
            if "impl_exists" not in rec:    # 欄位缺漏也算格式不對
                return ("紅燈紀錄缺 impl_exists 欄位(%s),格式不對即不放行。" % want)
            if rec.get("result") != "red":
                continue
            if ticket is not None and rec.get("ticket_id") != ticket:
                saw_ticket_mismatch = True
                continue
            if not python and rec.get("impl_file") != impl_rel:
                saw_impl_mismatch = True    # D5:別支同名實作的紅燈不算數
                continue
            if rec["impl_exists"] is False and (absent or not python):
                return None                 # 新檔案:紅燈時實作不存在
            if head is not None and rec.get("impl_hash") == head:
                return None                 # 既有檔案:紅燈對著改動前的碼發生
    except Exception as e:
        return ("紅燈紀錄無法解析(%s):%s —— 格式不對一律不放行。" % (rel(RUN_LOG), e))

    if saw_ticket_mismatch:
        return ("%s 有紅燈紀錄,但沒有一筆屬於當前票 %s。\n"
                "     舊票的紅燈不解鎖後續修改 —— 每張票要有自己的紅燈。"
                % (want, ticket))
    if saw_impl_mismatch:
        return ("%s 有本票的紅燈紀錄,但紀錄的 impl_file 都不是 %s。\n"
                "     同名測試檔可能對應別支同名實作 —— 紅燈要對著這一支實作發生才算數。"
                % (want, impl_rel))
    if saw_any:
        return ("%s 有執行紀錄,但沒有任何一筆是「紅燈,且發生在這次改動之前」。\n"
                "     合格的形狀:實作當時不存在,或紅燈是對著這支檔案在 HEAD 的\n"
                "     內容跑出來的。先寫實作再補跑紅燈不算 —— 那是補測試,不是紅綠燈。"
                % want)
    return ("%s 沒有任何執行紀錄 —— 無法證明它曾經紅過。" % want)


# ── 票 152(M1-b)D1 / D3:R3 的語言辨識、配對規則表、測試檔分類 ─────────────
#
# **R3 前後兩半只從這裡取資料**:`check()` 的前半(測試檔存在)與
# `redlight_missing()` 的後半(紅燈紀錄)接受同一組候選,不各自組路徑。
# 語言只看副檔名;`.kts`(例:`build.gradle.kts`)**不是** `.kt`,屬於「無配對規則語言」
# (POLICY P1:放行但可見,見 `check()` 與 `mode_pre_commit()`)。
R3_PYTHON = "python"
R3_KOTLIN = "kotlin"
R3_DART = "dart"
_R3_EXT = ((".py", R3_PYTHON), (".kt", R3_KOTLIN), (".dart", R3_DART))

# trace 標籤(D6 / D7)。字樣一律「未檢查」,**不得**寫成「不適用」「豁免」——
# Kotlin / Dart 的 R8 是**還沒有實作辨識方法**,不是政策決定它不必檢查。
TRACE_R8_UNCHECKED = u"R8:未檢查"
TRACE_R3_UNPAIRED = u"R3:無配對規則語言"

# Dart 的角色段:路徑中**第一個**出現的那一段決定這支檔案的角色。
_DART_ROLES = ("lib", "test", "integration_test")
_DART_TEST_ROLES = ("test", "integration_test")
# Kotlin 的測試來源集:建置系統本身不會把它們打包進產品。
# 比的是**第一個** `src` 段後面緊接的那一段(規格 v2 D3)—— 不是「任何位置的 `src/test`」:
# 主來源集內部的 `src/main/kotlin/x/src/test/Foo.kt` 會進產品(獨立審查 F1)。
_KOTLIN_TEST_SETS = ("test", "androidTest")
_KOTLIN_MAIN = ("src", "main", "kotlin")
# `[R3/無配對規則]` 訊息裡的「期望形狀」(與 `test_candidates` 的表同義)。
_R3_SHAPE_HINT = {
    R3_DART: "<pkg>/lib/<sub>/<stem>.dart → <pkg>/test/<sub>/<stem>_test.dart",
    R3_KOTLIN: "<module>/src/main/kotlin/<pkg>/<Name>.kt → <module>/src/test/kotlin/<pkg>/<Name>Test.kt",
}


def r3_language(rel_path):
    """R3 認得的語言(`R3_PYTHON` / `R3_KOTLIN` / `R3_DART`);其他回 None。只看副檔名。"""
    r = rel_path.replace("\\", "/")
    for ext, lang in _R3_EXT:
        if r.endswith(ext):
            return lang
    return None


def _dart_role(parts):
    """目錄段中第一個角色段的 (索引, 名稱);沒有回 (None, None)。檔名本身不算。"""
    for i, seg in enumerate(parts[:-1]):
        if seg in _DART_ROLES:
            return i, seg
    return None, None


def _find_segments(parts, seq):
    """`seq` 在目錄段中第一次連續出現的起點;沒有回 None。檔名本身不算。"""
    dirs = parts[:-1]
    n = len(seq)
    for i in range(len(dirs) - n + 1):
        if tuple(dirs[i:i + n]) == tuple(seq):
            return i
    return None


def test_candidates(rel_path, lang):
    """這支實作可接受的測試檔(repo 根相對 posix 路徑),依語言。

    | 語言 | 實作形狀 | 候選 |
    |---|---|---|
    | Python | 任何 `.py` | 既有三條,一個字不改(第一條 `tests/test_<base>.py`) |
    | Dart | 第一個角色段是 `lib`:`<pkg>/lib/<sub>/<stem>.dart` | `<pkg>/test/<sub>/<stem>_test.dart` |
    | Kotlin | 含 `src/main/kotlin/`:`<module>/src/main/kotlin/<pkg>/<Name>.kt` | `<module>/src/test/kotlin/<pkg>/<Name>Test.kt` |

    **形狀不符回空清單**(不是 None、不改走其他語言)—— 呼叫端據此以
    `[R3/無配對規則]` 擋下(D2)。Kotlin / Dart 只有一條候選:鏡像、不接受備援位置,
    避免同名混淆。
    """
    r = rel_path.replace("\\", "/")
    base = os.path.splitext(posixpath.basename(r))[0]
    d = posixpath.dirname(r)
    if lang == R3_PYTHON:
        return [
            "tests/test_%s.py" % base,
            posixpath.join(d, "test_%s.py" % base),
            posixpath.join("tests", d, "test_%s.py" % base),
        ]
    parts = r.split("/")
    if lang == R3_DART:
        i, role = _dart_role(parts)
        if role != "lib":
            return []
        return ["/".join(parts[:i] + ["test"] + parts[i + 1:-1] + [base + "_test.dart"])]
    if lang == R3_KOTLIN:
        j = _find_segments(parts, _KOTLIN_MAIN)
        if j is None:
            return []
        return ["/".join(parts[:j] + ["src", "test", "kotlin"]
                         + parts[j + 3:-1] + [base + "Test.kt"])]
    return []


def is_test_path(rel_path):
    """Kotlin / Dart 的測試檔(D3)。**純路徑判定**,範圍限於建置系統不打包進產品的位置。

    - Dart:`.dart`,而且路徑中**第一個**角色段是 `test` 或 `integration_test`
      (`lib/test/foo.dart` 的第一個角色段是 `lib` ⇒ 原始碼)。
    - Kotlin:`.kt`,而且目錄段中**第一個** `src` 後面緊接的那一段是 `test` 或 `androidTest`
      (`src/main/kotlin/test/Foo.kt` ⇒ 原始碼;`app/src/main/kotlin/x/src/test/Foo.kt`
      的第一個 `src/<來源集>` 是 `src/main` ⇒ 原始碼 —— 與 Dart「第一個角色段」同一個做法)。

    判為測試檔者在 `is_source_path()` 回 False,與 Python `tests/` 處理方式相同
    (ADR 0004:寫測試不需要先解鎖任何東西)。**不把 `test` 加進 `NON_SOURCE_DIRS`** ——
    那份只比第一段目錄,範圍過大。
    """
    r = rel_path.replace("\\", "/")
    lang = r3_language(r)
    parts = r.split("/")
    if lang == R3_DART:
        return _dart_role(parts)[1] in _DART_TEST_ROLES
    if lang == R3_KOTLIN:
        dirs = parts[:-1]
        if "src" not in dirs:
            return False
        i = dirs.index("src")
        return i + 1 < len(dirs) and dirs[i + 1] in _KOTLIN_TEST_SETS
    return False


def is_source_path(rel_path):
    """這個路徑是不是 R2/R3 的對象。黑名單反轉後的唯一判定點。

    抽成函式不只為了可讀:豁免清單要能斷言「裡面每一項本來都會被 R3 管」,
    而那個斷言若在測試裡自帶一份判定邏輯,測的就是它自己的副本(ADR 0003)。

    **先解 `..` 再比對**(framework-updates/82,`F-051`):`top` 取的是第一段,
    而 `docs/../pkg/thing.py` 的第一段是 `docs` —— 判成非原始碼,**R2/R3 不管它**。
    方向是 fail-open:**該管的檔案不被管**。
    判準與 `g1_guard._is_scratch()` 那一句逐字相同,而那句話寫在別的模組裡 ——
    **同一份判準寫在 A 模組的註解裡,不會讓 B 模組變安全。註解不是機制。**

    ⚠ **這一層不是唯一的一層。** 生產上唯一的呼叫點餵進來的 `r` 來自 `rel()`,
    而 `rel()` 的 `abspath` 已經把 `..` 收掉了;另一個消費端吃的是
    `git diff --cached --name-only`,git 的輸出也是正規化的。
    **所以本函式修的是契約,不是一個活著的洞** ——
    而兩層都在的意義是「哪一層失效都還有另一層」,
    那件事由 `TestBothLayersNormalizeAndNeitherIsLoadBearingAlone` 守著。
    """
    r = rel_path.replace("\\", "/")
    if r:
        r = posixpath.normpath(r)
    top = r.split("/")[0] if "/" in r else ""
    return not (top in NON_SOURCE_DIRS
                or PROTOTYPE_RE.match(r)
                or r.endswith(tuple(NON_SOURCE_EXT))
                or os.path.basename(r) in NON_SOURCE_NAMES
                or is_test_path(r))


def legacy_no_redlight(path=None, cwd=None):
    """機制上線前就存在、因此無法誠實提供紅燈紀錄的既有 .py。

    豁免的只有 R3 的**後半**(紅燈紀錄);前半(對應測試檔須存在)照常適用。

    為什麼不是「檔案已存在就豁免」:那個條件 **agent 隨時可以自己製造** ——
    建一個空檔,下一次寫入就成了「既有檔案」,規則自帶開關。
    凍結清單則進不去:每一項都必須在 LEGACY_GO_LIVE 的樹裡找得到(測試守住),
    偽造需要改寫歷史。同一個原則的第三次出現(閘門自我修改、票宣告接縫、本清單)。

    **fail-closed**:清單讀不到 = 沒有任何豁免,不是全部豁免。

    `path` / `cwd` 的語意見 `_legacy_list_lines`:**沒給讀 index,給了讀工作樹。**
    ⚠ **`check()` 裡 R3 的兩個呼叫端必須明確傳 `path=LEGACY_LIST`** ——
    寫入時點沒有 index 這回事(那個檔案可能根本還沒 `git add`)。
    留成裸呼叫的話,它們的行為會被預設值連帶換掉**而原始碼一個字都沒動**;
    守它的是 `test_r3_legacy_exemption_at_write_time_still_reads_the_worktree`。
    """
    lines, why = _legacy_list_lines(path, cwd)
    if why is not None:
        return set()
    return _entries_from_lines(lines)


def _legacy_unverifiable(rel_path, reason):
    """「**驗不了入場資格**」那一支的訊息。與「這一筆不在基準樹裡」刻意分開。

    **為什麼要分開**:兩者的下一步完全相反。
    「不在基準樹裡」= 這個檔案本來就該走紅燈,R3 兩半的既有訊息說的正是他該做的事。
    「驗不了」= 他去補測試是**白做的**,要修的是基準。
    拿前者的訊息去回答後者,就是票 55 記過的那種誤導 ——
    **`fail-closed` 保證的是「擋不擋」,不是「為什麼擋」,而人是照理由行動的。**

    ⚠ **不宣稱這解決了淺層 clone 的歷史缺失** —— 它把「查不到」轉成**擋**,
    不是消除。淺層 clone 下每一筆 legacy 豁免都會消失,那是**已知代價**,
    修法是把歷史取回來,不是刪清單條目。
    """
    return ("[R3/無法驗證] %s:它列在紅燈豁免清單裡,但**驗不了它的入場資格**。\n"
            "     %s\n"
            "     入場資格 =「這一筆在清單自己所載的 go-live 樹裡」,"
            "而現在這個問題沒有答案,\n"
            "     **而沒有答案不等於答案是「可以豁免」** —— 所以擋。\n"
            "     **這不是「你少寫了測試」** —— 照 R3 那兩句去補測試是白做的,"
            "要修的是基準。\n"
            "     淺層 clone:`git fetch --unshallow` 把歷史取回來。\n"
            "     **不要刪清單裡的條目** —— 刪了照樣驗不了(票 55)。"
            % (rel_path, reason))


def legacy_exemption(rel_path, path=None, cwd=None):
    """這個檔案拿不拿得到 legacy 豁免?回 `(granted, blocked_msg)`。**必須解包。**

    ## 與修法前的差別(票 133 批二 #10,選項 D)

    修法前:**在清單裡就算數**。而清單檔落在 `.agents/`(`is_source_path` 回 False),
    往末尾加一行就豁免到手 —— ADR 0006 說「R6 非有不可」防的正是這個,
    **而 R6 判的是 index 那一份,R3 讀的工作樹那一份沒有任何規則在守**。
    修法後:**在清單裡,而且那一筆要在清單自己所載的 go-live 樹裡。**

    ## 宣稱邊界(票面逐字,不得改寫)

    擋得住「**條目造假**」——往清單加一筆不在 go-live 樹裡的條目。
    **擋不住「基準造假」** —— 把第一行的 sha 換成一個較晚、且含目標的 commit。
    **本函式不驗證那個 sha 是不是核准的上線基準**(缺口登記在票 141)。

    ## 三種回傳(**未命中、不合格、驗不了是三件事**)

    | 回傳 | 意思 | 呼叫端 |
    |---|---|---|
    | `(True, None)` | 豁免成立 | 放行 |
    | `(False, None)` | 未命中 / 清單讀不到 / **那一筆確實不在基準樹裡** | 什麼都不做,R3 照常判 |
    | `(False, 訊息)` | 命中了,但**驗不了** | 回那則訊息 |

    「確實不在基準樹裡」**刻意不給專屬訊息** —— 理由見 `_legacy_unverifiable`。

    ## 一次讀取(**構造保證,不是紀律**)

    `lines` **只讀一次**,條目與 go-live sha 都從它長出來 ——
    與 `check_legacy_list()` 同一手法。**分開呼叫 `read_go_live()` 與
    `legacy_no_redlight()` 的話會各讀一次**,而兩次讀取之間來源可以不一致,
    混搭出「A 版的 sha × B 版的條目」—— 那份清單誰都沒寫過(票 55)。
    `check()` 也**只呼叫本函式一次**,兩個 legacy 呼叫點共用同一個結果。

    ## 成本:**未命中不查樹**(票面條件 5,不是可選的優化)

    membership 先判,沒命中就回 —— **一個子行程都不跑**。
    命中才跑兩次 `git cat-file -e`(基準在場一次、那一筆一次)。

    `path` / `cwd` 的語意見 `_legacy_list_lines`:**沒給讀 index,給了讀工作樹。**
    `check()` 兩處明確傳 `path=LEGACY_LIST`(工作樹)—— D **不改來源**。
    """
    lines, why = _legacy_list_lines(path, cwd)
    if why is not None:
        # 清單讀不到 = 沒有任何豁免,不是全部豁免。既有 fail-closed 語意,一個字沒動。
        return False, None
    if rel_path not in _entries_from_lines(lines):
        return False, None                      # **未命中 ⇒ 不查樹**
    go_live = _go_live_from_lines(lines)         # ← 與條目同一份 `lines`
    if not go_live:
        return False, _legacy_unverifiable(
            rel_path, "%s 沒有 go-live 基準(第一行應為 `# go-live: <sha>`)"
            % (rel(path) if path is not None else LEGACY_LIST_REL))
    present, why = legacy_baseline_present(go_live, cwd=cwd)
    if why is not None:
        return False, _legacy_unverifiable(rel_path, "問不動 git(%s)" % why)
    if not present:
        return False, _legacy_unverifiable(
            rel_path, "機制上線 commit %s 不在這個 repo(淺層 clone?歷史被改寫?"
                      "還是這裡根本不是 git repo?)" % go_live[:7])
    in_tree, why = legacy_entry_in_baseline(rel_path, go_live, cwd=cwd)
    if why is not None:
        return False, _legacy_unverifiable(rel_path, "問不動 git(%s)" % why)
    return bool(in_tree), None


PROVENANCE = os.path.join(ROOT, ".dev", "provenance.jsonl")   # 控制,不是證據

# 上游 repo 在**這台機器上**的位置。住使用者層、由人維護、gate 唯讀,
# 與 SHADOW_MAX 的安全閥同款(ADR 0012 的乙案形狀)。
#
# **不寫進 provenance.jsonl** 有兩個各自獨立的理由:
#   去識別化 —— 那是本機設定,不該跟著 commit 送進版控
#   不可自助 —— 欄位一旦可寫,指向一個自己控制的 repo 就能造出任意「上游物件」,
#               控制就不再是控制。
#
# **⚠ 更正(票 10,2026-09-07)**:這裡原本寫「放進 G1 保護清單之後 agent 改不動它」。
# **那句話沒有成立過** —— 實查 `~/.claude/g1-protected.txt`(65 行),
# `upstream` 0 次命中。同一支檔案的另一處(`upstream_shadow_violation` 的 docstring)
# 寫的才是實況:「目前沒有 G1 保護,改一行就能讓本條對本 repo 失效」。
# 兩處對同一個事實說法相反,而**寫著「改不動」的那一處聽起來像已經處理過了** ——
# 出口是票 89 第二階段(git 背書的錨),見 docs/adr/F-0016。
UPSTREAM_ROOTS = os.path.join(os.path.expanduser("~"), ".claude",
                              "upstream-roots.txt")


def read_upstream_root():
    """讀上游指標。回傳路徑或 None。**任何問題一律 None(= 沒有豁免)。**

    格式:恰好一行 `UPSTREAM_ROOT=<絕對路徑>`;`#` 註解與空行忽略。
    多行、少行、認不得的行 -> None。與 `read_shadow_clamp()` 同一套紀律。

    用 `utf-8-sig`:PowerShell 的 `Set-Content -Encoding utf8` 寫的是帶 BOM 的
    UTF-8,BOM 黏上鍵名就解析失敗 —— 而 fail-closed 系統的故障是隱形的,
    輸入端的坑要在進門前排掉。
    """
    try:
        lines = io.open(UPSTREAM_ROOTS, encoding="utf-8-sig").read().splitlines()
    except Exception:
        return None
    vals = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("UPSTREAM_ROOT="):
            v = line.split("=", 1)[1].strip()
            if v:
                vals.append(v)
        else:
            return None          # 不認得的行 -> 壞掉 -> fail-closed
    return vals[0] if len(vals) == 1 else None


def upstream_backed(rel_path, raw=None):
    """這個檔案是不是「與上游那個 commit 的物件逐位元組相同」的同步成品。

    `raw` 給值時,判的是**那些位元組**,不是工作樹那一份(票 10 的 R2 分支要判
    staged 的內容)。**預設不變**:`None` = 讀工作樹,R3 那一側的行為一個字都沒動。

    要解的問題:下游 repo 收到 sync 帶進來的實作時,R3 要求本地紅燈紀錄,
    而**紅綠燈迴圈在上游** —— 下游拿到的是成品,它從來沒有機會讓那些測試
    在實作不存在時紅過。legacy 名單只減不增,正確地不是出路(那是給機制
    上線前的既有碼,不是給新收到的成品)。

    判準:**與上游那個 commit 的物件逐位元組相同 ⇒ 紅燈責任在上游。**

    **provenance 是控制,不是證據,所以不得可自助。** 判定一律以
    `git show <commit>:<path>` 取上游物件的內容自己算雜湊,
    **不採信 provenance 檔案裡宣稱的 hash** —— 那個欄位是給人看的。
    手寫一筆 provenance 造不出一個上游沒有的 blob:偽造需要改上游,
    不是改本地檔案。這是「豁免條件必須無法自我服務」的第五次出現
    (閘門自我修改、票宣告接縫、legacy 清單、R3 的 HEAD 錨點,以及這裡)。

    雜湊前正規化行尾:`git show` 給的是物件裡的位元組(LF),
    工作樹在 autocrlf 的機器上是 CRLF,不正規化的話永遠不相等(ADR F-0013)。

    **fail-closed**:沒有紀錄、讀不動、上游問不到、內容對不上 —— 一律 False。
    """
    rec = None
    try:
        for line in io.open(PROVENANCE, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if r.get("path") == rel_path:
                rec = r          # 取最後一筆:同一個檔案可能被同步過多次
    except FileNotFoundError:
        # **「沒有這個檔」是正常狀態,不是錯誤** —— 這個 repo 從來沒同步過東西。
        # 歸進「讀不動」的話,訊息會把一個正常情況說成故障,
        # 而人會去查權限與路徑(票 26 那個「讀不到清單」的同型錯誤)。
        rec = None
    except Exception as e:
        return False, ("provenance 紀錄檔讀不動(%s):%s\n"
                       "     檔案在但解析不了 —— 那與「沒有同步歷史」是兩件事。"
                       % (rel(PROVENANCE), e))
    if not rec:
        return False, ("%s 沒有 provenance 紀錄 —— 它不是同步進來的成品,"
                       "所以紅燈責任在本地。" % rel_path)

    # **位置一律取自指標檔,不看紀錄裡的 upstream_root。**
    # 紀錄是可寫的;判定要走一個 agent 動不了的來源,否則指向一個自己控制的
    # repo 就能造出任意「上游物件」——「宣稱的 hash 不採信」是同一個原則。
    root = read_upstream_root()
    commit = rec.get("upstream_commit")
    upath = rec.get("upstream_path") or rel_path
    # **兩個分支拆開**(票 13 C):修法不同就不能共用一句話 ——
    # 前者要去修指標檔,後者要去修 sync 產出的紀錄。
    if not root:
        return False, ("上游指標檔不可用(讀不到或格式不對):%s\n"
                       "     格式是恰好一行 `UPSTREAM_ROOT=<絕對路徑>`。\n"
                       "     (該層無法再細分原因 —— 待後續)"
                       % rel(UPSTREAM_ROOTS))
    if not commit:
        return False, ("provenance 紀錄缺 `upstream_commit` 欄位 —— "
                       "沒有基準點就無從比對。這是 sync 產出的紀錄有問題,"
                       "不是指標檔的問題。")
    try:
        out = subprocess.run(["git", "-C", root, "show",
                              "%s:%s" % (commit, upath)], capture_output=True)
        if out.returncode != 0:
            return False, ("上游那個物件問不到:`%s:%s`(上游 %s)。\n"
                           "     commit 或 upstream_path 對不上上游的樹。"
                           % (commit[:12], upath, root))
        if raw is None:
            with io.open(os.path.join(ROOT, rel_path.replace("/", os.sep)), "rb") as f:
                local = f.read()
        else:
            local = raw
        rl = _redlight()
        if rl.content_hash(out.stdout) == rl.content_hash(local):
            return True, None
        return False, ("內容與上游物件**漂移**了(不再逐位元組相同)。\n"
                       "     豁免的判準就是「相同」—— 改過一個位元組,"
                       "紅燈責任就回到本地。")
    except Exception as e:
        return False, "比對上游物件時出錯(%s)—— 問不到答案一律不豁免。" % e


def staged_blob(rel_path, cwd=None):
    """index 裡的那些位元組(`git show :<path>`)。取不到回 `None`。

    **為什麼不是工作樹**:commit 要判的是**要進 commit 的那一份**。
    工作樹與 index 可以不同(`git add` 之後又改了一次),而讀錯對象的失敗方式是
    **靜默的** —— 兩者多數時候一樣,所以日常與測試都不會發現,只有在
    「先 add 一份乾淨的、再把工作樹改壞」時才漏,而那正是要防的形狀
    (票 07 / F-046 那條「判定對象」的判準換到提交時點)。

    **取不到一律 `None`,呼叫端不得退回工作樹** —— 退回去就是判錯對象,
    而且是往 fail-open 的方向錯。

    `cwd`(票 133 批一新增,預設 `ROOT`):讓紅燈測試餵一個臨時 repo。
    **既有呼叫端不傳它,行為完全不變。**
    """
    try:
        out = subprocess.run(["git", "-C", cwd or ROOT, "show", ":%s" % rel_path],
                             capture_output=True)
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def staged_text(rel_path, cwd=None):
    """**index** 那一份的文字。回 `(text, None)` 或 `(None, 理由)`(票 133 批一)。

    位元組來自 `staged_blob`,解碼走**同一個** `decode_text` ——
    來源是一格開關,解碼只留一份。

    **必須解包。** 回的是 tuple,而 `(None, "…")` 在 `if` 裡**是真的** ——
    忘了解包的話 fail-closed 整條翻成 fail-open(票 13 C 的同一個失敗方式)。
    """
    raw = staged_blob(rel_path, cwd=cwd)
    if raw is None:
        return None, ("`%s` 不在 index 裡(`git show :%s` 問不到)" % (rel_path, rel_path))
    return decode_text(raw), None


def upstream_identical_staged(rel_path):
    """R2 的內容豁免判準(票 10):**staged 的位元組**與上游那個 commit 的同路徑
    物件逐位元組相同嗎(行尾正規化後)。回 `(bool, 說明)`。

    要解的事:同步要寫 `.claude/portable/*.py`、`.claude/hooks/*.py`,而那些在
    目標 repo 是原始碼;下游停在前置站時 R2 擋 commit。紙上流程是「人手動把
    `current_stage` 改成 implement,做完再改回去」——
    **窗口期間 R2 對整個 repo 都是開的**,實測 57 分 38 秒、逾 1 小時 08 分各一次。
    綁內容就沒有窗口,也就沒有「忘記關窗」這個失效模式。

    釘的 commit 是 `.dev/provenance.jsonl` 裡**該 path 最後一筆**的 `upstream_commit`
    —— 也就是 `status.py` 印的 waterline(票 100)。**不是上游 HEAD**:
    HEAD 會動,而「碰巧等於上游 HEAD」的本地檔從來沒有被同步過(裁決 2026-09-07,甲案 A)。

    **無法自我服務**:條件是「這個位元組序列等於上游那份」,agent 造不出一個
    上游沒有的內容 —— 偽造得先改上游。
    **已知邊界(原地登記,不擴大)**:指標檔 `~/.claude/upstream-roots.txt`
    目前**不在** G1 保護清單裡,改一行就能換掉「上游是誰」。那是票 89 第二階段
    (git 背書的錨)的守備範圍,見該票 §三(裁決 2026-09-07,乙案)。

    **必須解包** —— 回的是 tuple,`(False, "…")` 在 `if` 裡**是真的**(票 13 C)。
    """
    raw = staged_blob(rel_path)
    if raw is None:
        return False, ("取不到 staged 內容(`git show :%s` 問不到)—— "
                       "判不出來一律不豁免,而且不退回工作樹(那是另一份東西)。"
                       % rel_path)
    return upstream_backed(rel_path, raw=raw)


def is_bare_package_marker(rel_path, content, at_commit=False):
    """__init__.py 且不含任何 def/class —— 純套件標記,沒有行為可測。

    放進去任何邏輯就不再是標記,R3 立刻恢復適用(fail-closed)。

    ## 來源綁**執行上下文**(票 133 #11,裁決 2026-09-23)

      `content` 有給值        -> 用它(**兩個時點都是**,行為一個字沒動)。
      `content is None` + 提交 -> 讀 **index**(`staged_text`)。
      `content is None` + 寫入 -> 讀**工作樹**(既有行為,一個字沒動)。

    **寫入時點沒有 index 這回事** —— 檔案可能還沒 `git add`。

    量到的(隔離 repo,`check(at_commit=True)`):舊版在提交時讀工作樹,
    於是 `git add` 一個含 `def` 的 `__init__.py`、再把工作樹改空,
    **豁免到手而進歷史的是含 `def` 那一份**(隔離 `mode_pre_commit` 退出碼 0);
    反方向則是誤擋(index 是空的純標記,卻因工作樹有 `def` 被擋)。

    ## index 讀不到 -> **不豁免,但【不提前返回】**(乙案)

    依據是**維持豁免鏈的語意**:#11 是**豁免**不是擋 ——
    無法確認資格就**不授予**,**仍交由後續規則判定**
    (票宣告 / #12 / #13 / R3 紅燈半)。
    提前返回會**跳過那些本來合法的豁免**,那是另一條規則的職責範圍,
    不該由本函式決定。

    **「成功讀得空字串」與「讀取失敗」是兩件事**:
    前者是**真的純標記**(`body` 為 `""` ⇒ 不匹配 ⇒ 豁免);
    後者回 `False`(不豁免)。兩者在本函式裡分屬不同分支,沒有混在一起。

    ## 判準本身**一個字沒改**

    仍是「檔名為 `__init__.py` **且未匹配** `^\\s*(def|class)\\s`」。
    ⚠ **那不等於「完全沒有程式碼」** —— `import` / 頂層賦值 / `lambda` /
    `async def` 在這條判準下都算純標記。**那是判準問題,不是來源問題**,
    不在本次修法範圍(登記在票 133 的待辦段)。
    """
    if os.path.basename(rel_path) != "__init__.py":
        return False
    body = content
    if body is None:
        if at_commit:
            # **不退回工作樹** —— 提交要判的是要進這次 commit 的那一份。
            # 讀不到就不豁免,**但不回訊息、不提前返回**(見上面的乙案理由)。
            body, why = staged_text(rel_path)
            if why is not None:
                return False
        else:
            try:
                body = io.open(os.path.join(ROOT, rel_path),
                               encoding="utf-8").read()
            except Exception:
                return False
    return not re.search(r"^\s*(def|class)\s", body or "", re.M)


def note_exemption(bucket, path, base, ticket, declared_in,
                   reason="ticket-declared"):
    """把「這次判定用到了一個豁免」收進 bucket。**不寫檔。**

    原本這裡直接寫帳本,而且寫在**判決之前** —— 於是:
      - 被後面的規則擋下的嘗試照樣記一筆(沒有人走成後門,帳上卻有一筆)
      - `check()` 有了副作用,**跑一次測試就多一筆**(測試自己會呼叫它)
    兩者相乘,19 筆 gate-self 對上零位元組變更。帳本從頭到尾沒觀測過任何寫入。

    判定與記錄因此分家:`check()` 只回答問題,強制點(mode_hook /
    mode_pre_commit)才知道「真的有人要寫」,記錄屬於那裡(票 08)。
    """
    if bucket is None:
        return
    bucket.append({"file": path, "module": base, "ticket": ticket,
                   "declared_in": declared_in, "reason": reason})


def _hash_bytes(raw):
    """與紅燈紀錄同一個雜湊定義(行尾正規化),兩邊才比得起來(F-058)。"""
    try:
        return _redlight().content_hash(raw)
    except Exception:
        return None


def exemption_record(ex, verdict, at_commit, stage, ticket, content, tool=None, advisory=None):
    """組出一筆帳本紀錄。

    `outcome` 把「豁免真的被用掉」與「嘗試被後面的規則擋下」分開 ——
    ADR 0004 的「某一輪十筆就是把後門當日常通道」只該算 granted。

    `changes_bytes` 回答本票的原始問題:19 筆豁免對上零位元組變更。
    **None 不是 False** —— None 是「不知道有沒有變」(提交時、或 anchor 套不上,
    算不出結果內容),False 是「確定沒變」。把前者寫成後者,對帳會看到
    一串「都沒改」而其實是「都不知道」。
    """
    before = None
    try:
        with io.open(os.path.join(ROOT, ex["file"]), "rb") as f:
            before = _hash_bytes(f.read())
    except Exception:
        before = None
    after = _hash_bytes(content.encode("utf-8")) if content is not None else None
    changed = None if (before is None or after is None) else (before != after)
    rec = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "file": ex["file"], "module": ex["module"],
        "ticket": ex.get("ticket") if ex.get("ticket") is not None else ticket,
        "stage": stage,
        "declared_in": ex["declared_in"], "reason": ex["reason"],
        # gate.py 不看 tool_name(判定一律 fail-closed,不退回白名單),
        # 擋住 Read 的只有 settings.json 的 matcher。帳本要說得出來源,
        # 否則「有幾筆」又是一個解釋不了的數字。
        "tool": tool,
        "outcome": "blocked" if verdict else "granted",
        "blocked_by": rule_of(verdict) if verdict else None,
        "at_commit": bool(at_commit),
        "content_hash": before, "result_hash": after, "changes_bytes": changed,
    }
    # 降級提示(刪規則輪):沒有擋,所以 outcome 照 granted;判定訊息另記一欄。
    # **只在有提示時才加這個鍵** —— 其餘紀錄的形狀一個字不變。
    if advisory:
        rec["advisory"] = advisory_note(advisory)
    return rec


def log_exemptions(bucket, verdict, at_commit, content=None, tool=None, advisory=None):
    """在**強制點**把這一次判定用到的豁免寫進帳本。

    記錄失敗仍然 fail-closed:豁免的正當性建立在「它被記錄下來、可被逐筆對帳」
    上面(ADR 0004/0006)。記不下來還照給,等於給了一個沒有人看得到的豁免。
    """
    if not bucket:
        return
    stage, ticket = load_stage()
    for ex in bucket:
        rec = exemption_record(ex, verdict, at_commit, stage, ticket, content,
                               tool=tool, advisory=advisory)
        try:
            _append_jsonl(EXEMPTION_LOG, rec)
        except Exception as e:
            _err("[閘門/fail-closed] 豁免無法記帳(%s):%s\n"
                 "     記不下來的豁免不算數 —— 對帳看不到它,等於它沒發生過。\n"
                 % (rel(EXEMPTION_LOG), e))
            raise SystemExit(2)


def _ledger_malformed(path, lineno, raw, kind):
    """豁免帳本有壞行 ⇒ 硬錯誤(票 167 Q1:fail-closed,不經降級組)。

    走 `log_exemptions` 寫入失敗那一段的同一個出口:`_err` + `SystemExit(2)`。
    **訊息刻意不回顯該行原文** —— 壞行可能含路徑、帳號等受保護內容,
    回顯會讓守衛訊息再觸發守衛。定位靠行號、長度與雜湊。
    雜湊定義:sha256(該行內容的 utf-8 位元組,不含 CR/LF 行尾)。
    """
    content = raw.rstrip("\r\n")
    _err(u"[閘門/fail-closed] 豁免帳本有 malformed record,判定不了豁免 —— 一律擋下(票 167)。\n"
         u"     帳本:%s\n"
         u"     行號:%d\n"
         u"     錯誤類型:%s\n"
         u"     原始行長度:%d 字元\n"
         u"     該行 SHA-256:%s(utf-8,不含 CR/LF 行尾)\n"
         u"     修復:依票 167 AC-6 的隔離程序,把該行搬進 .dev/gate-exemptions.quarantine.jsonl"
         u"(先備份主帳本),再從主帳本刪除該行。本訊息刻意不回顯該行原文。\n"
         % (rel(path), lineno, kind, len(content),
            hashlib.sha256(content.encode("utf-8")).hexdigest()))
    raise SystemExit(2)


def _append_jsonl(path, rec):
    """追加一筆 JSON Lines。抽成函式是為了讓「寫入失敗」可以被測試注入。

    **只收物件**(票 167 AC-4):`json.dumps(None)` 正好是 `null`,而那一行
    在讀取端是 malformed record。拒寫、出聲、丟 `TypeError` —— 呼叫端的
    `except` 會接到它(`log_exemptions` 因此照舊 `SystemExit(2)`)。
    """
    if not isinstance(rec, dict):
        _err(u"[閘門/帳本] 拒絕寫入非物件紀錄(型別 %s)到 %s —— 帳本每一筆都必須是 JSON 物件(票 167)。\n"
             % (type(rec).__name__, rel(path)))
        raise TypeError(u"帳本紀錄必須是 dict,實得 %s" % type(rec).__name__)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def self_modification_note(rel_path):
    """閘門自我修改的豁免說明。靜默的洞比會叫的洞危險(F-011 的教訓)。"""
    if rel_path not in GATE_SELF:
        return None
    return ("[R2/自我修改豁免] %s:閘門自身,不受站別限制 —— 已記錄。\n"
            "     理由:閘門把站別卡住時,修法需要改本檔;R2 管到它就把人鎖在外面(docs/adr/0004)。\n"
            "     R3 沒有例外:寫測試不需要先解鎖任何東西。" % rel_path)


def check(path, content, at_commit=False, trace=None, exemptions=None):
    """回傳 None(放行)或違規訊息字串。content 為 None 時從磁碟讀。

    **本函式是純判定,不寫任何檔案。** 用到的豁免收進 `exemptions`(呼叫端傳入的
    串列),由強制點決定要不要記帳 —— 因為只有強制點知道「真的有人要寫」。
    原本這裡直接寫帳本,於是跑一次測試就多一筆豁免紀錄(票 08)。

    at_commit 改變 R2 的問題,不是放寬它:
      寫入時問「現在這一站可以寫原始碼嗎」—— 防的是還沒談清楚就開始寫。
      commit 時問「你是不是還停在前置站就在交原始碼」—— 實作做完後站別本來就會
      往 review / idle 走,拿寫入時的問題去問 commit 會擋掉每一次合法提交。

    at_commit 也改變 **R1 與 R8 的判定對象**(票 133 批一 ② / ③),同樣不是放寬它:
      `content` 有給值 -> 用它(前哨:這次編輯之後會變成什麼,還沒進 index)。
      content 為 None + 寫入時點 -> 讀工作樹(診斷/前哨入口,行為一個字沒動)。
      content 為 None + commit 時點 -> 讀 **index**,取不到 fail-closed。
    **來源綁執行上下文,不綁函式** —— 共用一個讀取函式不等於共用一個正確對象。
    (所以 `read_text_or_none` 與 `staged_text` 兩支都在,誰用哪一支由時點決定。)
    """
    r = rel(path)

    # **repo 以外的路徑不歸這裡管。**
    # 六站流程規則管的是這個 repo。`rel()` 對外部檔案會產生 `../../..` 開頭的路徑,
    # 而 `is_source_path` 看到 top 是 `..`(不在非原始碼清單裡)就判成原始碼 ——
    # 於是編輯 `~/.claude/` 底下任何 .py 都被 R2 誤擋。誤擋面積大到會讓人關掉整個 hook,
    # 而關掉的涵蓋率是零(F-031)。repo 外的破壞性動作由 G1 負責,不是這條規則的職責。
    if r == ".." or r.startswith("../"):
        return None

    # R1 規格書禁止夾程式碼
    # 兩個路徑都算規格書:docs/specs/(自維護時期)與 .scratch/<feature>/spec.md
    # (官方 local-markdown issue tracker 的規定位置)。只守前者的話 R1 在官方佈局下是死規則。
    if r.startswith("docs/specs/") or re.match(r"^\.scratch/[^/]+/spec\.md$", r):
        if trace is not None:
            trace.append("R1")
        body = content
        if body is None and at_commit:
            # **commit 時點的權威輸入是 index,不是工作樹**(票 133 批一 ②)。
            #
            # R1 的命題是「規格書裡不得夾程式碼」,而「那份規格書」指的是
            # **要進歷史的那一份** —— 進歷史的是 index。舊版兩個時點都讀工作樹 ⇒
            # `git add <夾了碼的版本>` 之後把工作樹改乾淨,R1 綠、程式碼進歷史,
            # **零告警**。失敗方式是靜默的:兩份多數時候一樣,所以日常照不到它。
            #
            # **答案不是從「R9 也是 index」推出來的**:R1 判的對象就是那個規格檔
            # 本身,而那個檔會被這次 commit 帶走 ⇒ index 是它唯一正確的對象。
            # (對照:`content` 有給值那條路的正確對象**不是** index —— 那是前哨,
            #  問的是「這次編輯之後會變成什麼」,它還沒進 index,也不該進。
            #  票 133 的硬限制:**共用一個讀取函式不等於共用一個正確對象**。)
            #
            # ⚠ **必須解包** —— `staged_text` 回的是 tuple,而 `(None, "…")`
            # 在 `if` 裡**是真的**;忘了解包的話 fail-closed 整條翻成 fail-open。
            body, why = staged_text(r)
            if why is not None:
                # **不退回工作樹**(`staged_blob` 的 docstring 逐字要求)。
                # 但**方向對不代表訊息對**:只說「讀不到」會讓人去找一個不存在的
                # 損壞檔案,而這裡沒被滿足的前提是「它要在 index 裡」。
                # 訊息要指向那個前提(票 13),所以直接寫出 `git add`。
                return ("[R1/fail-closed] %s:%s\n"
                        "     R1 判的是**要進這次 commit 的那一份**,所以讀 index "
                        "不讀工作樹。\n"
                        "     它不在 index 裡 ⇒ 「這份規格書裡有沒有程式碼」這個問題"
                        "沒有答案,\n"
                        "     而沒有答案不等於答案是「沒有」。\n"
                        "     修法:`git add %s`(規格書剛寫好還沒 add 就是這個狀態)。\n"
                        "     **不退回工作樹** —— 那是另一份東西,退回去就是判錯對象。"
                        % (r, why, r))
        elif body is None:
            try:
                with io.open(os.path.join(ROOT, r), encoding="utf-8") as f:
                    body = f.read()
            except Exception as e:
                # 讀不到內容 = 「規格書裡有沒有程式碼」這個問題**沒被回答**,
                # 而沒被回答不等於答案是「沒有」。原本這裡 return None(放行)。
                return ("[R1/fail-closed] %s:讀不到內容(%s),無法判定規格書裡有沒有程式碼。\n"
                        "     閘門壞掉時只能更嚴,不能更鬆。" % (r, e))
        if CODE_IN_SPEC_RE.search(body or ""):
            return ("[R1] %s:規格書禁止含程式碼。spec 站只描述『要解決什麼問題』與"
                    "『怎樣算做完』,請移除 code 圍籬 / def / import / function。" % r)
        return None

    if not is_source_path(r):
        return None

    if trace is not None:
        trace.append("R2")

    stage, ticket = load_stage()
    # 來源綁**執行上下文**(票 133 批二 #8/#9,裁決 2026-09-22 採 B3):
    #   寫入 -> 工作樹(改了就生效,不必先 `git add`)
    #   提交 -> **index**(判的是要進這次 commit 的那一份)
    # **只呼叫一次** —— #8(可寫站 / 範圍)與 #9(research 豁免)共用底下這個
    # `stages`,所以「同一次判定用兩版定義」那個中間狀態**構造不出來**。
    # 前輪實測:只換 #9 的候選(B1)會在混搭輸入下用一份「這一站不可寫」的定義
    # 發出 research 豁免 —— 共用一次讀取就是為了讓那件事不可能發生。
    stages, flow, defs_err = load_stage_defs(
        source="index" if at_commit else "worktree")

    # 閘門自身:R2 豁免(死鎖),R3 不豁免。放行但**不靜默** —— 記帳並回報。
    gate_self = r in GATE_SELF
    if gate_self:
        # `declared_in` 記**編號**不記路徑(票 116 B-8):帳本跟著 repo 走,
        # 而 `docs/adr/` 在 portable-manifest 標 `ask`(安裝時不帶過去)——
        # 路徑只在寫它的那台 repo 上有意義。**引身分,不引位置。**
        note_exemption(exemptions, r, os.path.splitext(os.path.basename(r))[0],
                       ticket, "0004",
                       reason="gate-self-modification")
        _err(self_modification_note(r) + "\n")

    # R2-fc fail-closed:定義讀不到就不知道哪站可寫 —— 一律不放行
    if defs_err and not gate_self:
        return with_stage_def_source(
            "[R2/fail-closed] %s:站別定義不可用,原始碼寫入一律擋下。\n"
            "     原因:%s\n"
            "     閘門壞掉時只能更嚴,不能更鬆。修好定義檔後再寫。" % (r, defs_err),
            at_commit)

    # 站別讀不到 -> 兩個時點都擋。這是唯一與時點無關的 R2 分支:
    # 「你停在哪一站」這個問題本身沒有答案時,兩種問法都答不出來。
    if stage == UNREADABLE_STAGE and not gate_self:
        # **印出實際查找的絕對路徑**(票 31 / #10)。
        # `.dev` 打成 `.dve` 時,`git status` 看不見(整個目錄被 gitignore,
        # 新目錄同樣被 ignore),而訊息只說「讀不到」——
        # 於是人對著一個**存在的、名字差一個字母**的目錄找不存在的檔案。
        # 那條路徑本身就是證據:一眼看到 `…\.dve\pipeline.json` 就知道了。
        #
        # **路徑放第二行之後,不放第一行。** 它含使用者名稱,而 `log_shadow`
        # 只把訊息的**第一行**寫進 `.dev/shadow-log.jsonl`(持久檔)——
        # 放第一行的話,每一次影子攔截都會把使用者名稱寫進檔案。
        # 人看得到,證據檔存不到。
        return ("[R2/fail-closed] %s:讀不到流程狀態(%s)。\n"
                "     不知道停在哪一站,不等於停在 idle —— 後者在提交時是放行的。\n"
                "     實際查找的位置:%s\n"
                "     （目錄名打錯時這條路徑就是證據 —— `.dev` 與 `.dve` 差一個字母,\n"
                "      而狀態目錄被 gitignore,`git status` 不會告訴你。)\n"
                "     修好 pipeline.json 再繼續。" % (r, rel(PIPELINE), PIPELINE))

    # 值域(票 158 C0-1):站名不在 `stages[].id` ⇒ 兩個時點都擋。
    # 提交時的前置站判定只問 `stage in pre_implement`,打錯的站名不在集合內就放行。
    if stage not in {s["id"] for s in stages} and not gate_self:
        return with_stage_def_source(
            "[R2] %s:current_stage='%s' 不合法(不在 %s 的 stages[].id)。\n"
            "     跳過流程請由使用者自行修改 .dev/pipeline.json 的 current_stage"
            % (r, stage, STAGES_DEF_REL),
            at_commit)

    writable = writable_stage_ids(stages)

    # 路徑範圍寫入(research 站):allows_src_write 綁**路徑**不綁階段。
    # 宣告了 src_write_scope 的站,只能寫該範圍底下 —— 範圍外一律擋,不分時點。
    # agent 能自己寫 pipeline.json 宣告階段,所以把豁免爆炸半徑縮到零:
    # 不管誰宣告 research,都寫不了生產碼。
    stage_def = next((s for s in stages if s.get("id") == stage), None)
    scope = stage_def.get("src_write_scope") if stage_def else None
    if scope and not gate_self:
        sc = scope.rstrip("/")
        if not (r == sc or r.startswith(sc + "/")):
            return with_stage_def_source(
                "[R2/範圍] %s:current_stage='%s' 只能寫 %s 底下的原始碼。\n"
                "     這是探索區,寫不了生產碼 —— 要進生產,把檔案**移出** %s,\n"
                "     那是必須走六站的事件(不是第三條出口)。" % (r, stage, scope, scope),
                at_commit)
        # 範圍內:R2 放行(research 本來就在 writable 集合裡,下面的檢查會過),落到 R3

    if gate_self:
        pass  # R2 豁免已在上面記帳並回報;R3 在下方照常適用
    elif at_commit:
        # 前置站 = 第一個可寫站之前的所有站。停在那裡卻在交原始碼,代表寫在該寫之前。
        ids = [s["id"] for s in stages]
        first_writable = next((i for i, s in enumerate(stages) if _declares_src_write(s)), len(ids))
        pre_implement = set(ids[:first_writable]) - {"idle"}
        if stage in pre_implement:
            # 票 10 —— **內容豁免:綁內容,不綁站別。**
            # staged 的位元組與上游 provenance 釘住的那個 commit 的同路徑物件
            # 逐位元組相同(行尾正規化後)-> 放行,而且不必動 pipeline.json。
            # **只在這裡**:前哨那一側不做(本刀範圍),而同步工具本來就不經前哨
            # (`sync.py` 用 python io 直接寫檔,不走檔案工具)。
            # **不 return** —— R3 在下方照常適用(理由同 ADR 0004:
            # 寫測試不需要先解鎖任何東西)。
            up_ok, up_why = upstream_identical_staged(r)
            if up_ok:
                # 編號不記路徑(票 116 B-8)。**這一條特別要緊**:
                # `F-0016` 是票 10 之後才有的 ADR,兩個下游都沒有那個檔 ——
                # 記路徑的話,下一次 sync 帶下新 gate.py 的那一刻,
                # 這裡就開始寫一個下游永遠不會有的檔名。
                note_exemption(exemptions, r,
                               os.path.splitext(os.path.basename(r))[0], ticket,
                               "F-0016",
                               reason="upstream-identical")
            else:
                # **說出是哪一個前提沒滿足**,不是把人指向錯的方向(票 13):
                # 缺指標檔要去修使用者層,缺 provenance 要去跑 sync,
                # 漂移要去看內容 —— 三種修法完全不同,不能共用一句話。
                return with_stage_def_source(
                    "[R2/commit] %s:current_stage='%s' 是前置站,卻要提交原始碼。\n"
                    "     代表這些碼寫在該寫之前。回頭把流程走完,"
                    "或由使用者調整 current_stage。\n"
                    "     上游內容豁免不適用:%s" % (r, stage, up_why),
                    at_commit)
        # 這裡不可 return —— 只有 R2 的問法要換,R3 在 commit 時同樣要驗,
        # 而且權威層更該驗。早一版寫成 return None,等於把 R3 在 commit 時整個跳過。

    # R2 只有宣告 allows_src_write 的站能寫原始碼(站名定義來自 pipeline-stages.yaml)
    elif stage not in writable:
        return ("[R2] %s:目前 current_stage='%s',不可寫入原始碼"
                "(可寫入的站:%s)。\n"
                "     流程 %s\n"
                "     站名定義:.agents/pipeline-stages.yaml(唯讀)\n"
                "     跳過流程請由使用者自行修改 .dev/pipeline.json 的 current_stage\n"
                "     若這不是原始碼(誤擋):把它的目錄加進 %s;\n"
                "     **不得退回白名單** —— 三次 fail-open 缺陷都源自白名單思維(docs/adr/0003)"
                % (r, stage, "/".join(sorted(writable)) or "(無)", flow, exemption_hint(r)))

    # R3 對應測試檔須先存在 —— 依語言分派(票 152 D2)。
    # 原本是 `if r.endswith(".py"):`,於是 `.kt` / `.dart` 被判成原始碼、過了 R2,
    # 然後**整段跳過 R3 / R8 落到 `return None`**:不擋、不出聲、trace 也不記。
    lang = r3_language(r)
    if lang is None:
        # POLICY P1(Jeff 2026-10-13):沒有配對規則的語言(`.kts`、`gradlew`、`.sh`…)
        # **放行,但可見** —— trace 記下,提交輸出列出(`mode_pre_commit`)。
        # 改成擋會影響所有現有下游,超出 M1-b 的目標句。
        if trace is not None:
            trace.append(TRACE_R3_UNPAIRED)
    else:
        # trace 的語意是「這條規則的職責範圍被進入」,不是「它做出了判決」。
        # 記錄點必須在判定之前 —— 跳過判定就等於跳過記錄,偵測「規則被跳過」的
        # 機制自己會被同一個跳過略過。
        if trace is not None:
            trace.append("R3")
            trace.append("R8" if lang == R3_PYTHON else TRACE_R8_UNCHECKED)

        # R8:生產程式碼(非 research/)不得 import research/。
        # 反方向放行(research 可 import 生產資料層),所以只擋生產這一側。
        # **邊界比對**:研究套件是 `research`,不是 `research_utils`(F-051,在 imports_research 裡)。
        # **只對 Python**(POLICY P2):Kotlin / Dart 尚未提供檢查,trace 記「R8:未檢查」——
        # 原樣套 Python 語法樹會把每一支 .kt / .dart 都判成解析失敗而全擋。
        if lang == R3_PYTHON and not _under_research(r):
            # 判定對象是**套用編輯後的整檔結果**,不是編輯片段(票 07 / F-046)。
            #
            # content 為 None = 呼叫端算不出結果。**而那有兩種,對象不同**
            # (票 133 批一 ③):
            #   提交時   -> 要進歷史的是 **index** 那一份,讀它。
            #   anchor 套不上(前哨)-> 這次編輯本來就會失敗,磁碟現況是唯一
            #                          有意義的近似,維持舊行為。
            # 舊版兩種都讀工作樹 ⇒ `git add <import 了 research 的版本>` 之後
            # 把工作樹改乾淨,R8 綠、對 research/ 的依賴進歷史,**零告警**。
            #
            # **答案不是從「R1 / R9 也是 index」推出來的**:R8 判的對象就是那個
            # .py 檔本身,而那個檔會被這次 commit 帶走 ⇒ index 是它唯一正確的對象。
            # 票 133 的硬限制:**共用一個讀取函式不等於共用一個正確對象** ——
            # 所以 `read_text_or_none` 本身一個字沒動(它的另一個呼叫端
            # `content_after_edit` 要的就是工作樹)。
            #
            # ⚠ **必須解包** —— `staged_text` 回的是 tuple,而 `(None, "…")`
            # 在 `if` 裡**是真的**;忘了解包的話 fail-closed 整條翻成 fail-open。
            body = content
            if body is None and at_commit:
                body, why = staged_text(r)
                if why is not None:
                    # **不退回工作樹**(`staged_blob` 的 docstring 逐字要求)。
                    # 訊息要指向那個**沒被滿足的前提**(票 13),不是只說「讀不到」。
                    # 而且要與底下兩段出口分得開 —— 票 07 的代價逐字:
                    # 誤導的訊息比沒有訊息貴,它讓人去檢查一個根本沒問題的地方。
                    return ("[R8/fail-closed] %s:%s\n"
                            "     R8 判的是**要進這次 commit 的那一份**,所以讀 index "
                            "不讀工作樹。\n"
                            "     它不在 index 裡 ⇒ 「它有沒有 import research/」"
                            "這個問題沒有答案,\n"
                            "     而沒有答案不等於答案是「沒有」。\n"
                            "     修法:`git add %s`。\n"
                            "     **不退回工作樹** —— 那是另一份東西,"
                            "退回去就是判錯對象。"
                            % (r, why, r))
            elif body is None:
                body = read_text_or_none(os.path.join(ROOT, r))
            if body is None:
                # 原本這裡是 `body = ""` —— 讀不到被翻譯成「檔案是空的」,
                # 而空檔案什麼都沒 import,正好是最鬆的答案:一個靜默的 fail-open。
                # 訊息要說「讀不到」,不是「你 import 了 research」:
                # 誤導的訊息比沒有訊息貴,它讓人去檢查一個根本沒問題的地方。
                return ("[R8/fail-closed] %s:讀不到內容,無法判定它有沒有 import research/。\n"
                        "     閘門壞掉時只能更嚴,不能更鬆。" % r)
            if not parses_as_python(body):
                # 擋,但說對原因。fail-closed 的方向不變,變的是它承認自己
                # 看不懂 —— 而不是把「看不懂」講成「你 import 了 research」。
                return ("[R8/fail-closed] %s:編輯後的結果不是合法 Python,"
                        "無法判定它有沒有 import research/。\n"
                        "     先把語法修好 —— 這不是 import 違規,是這一份結果本身解不開。\n"
                        "     (看不懂這段碼時閘門只能更嚴,不能更鬆。)" % r)
            if imports_research(body):
                return ("[R8] %s:生產程式碼不得 import research/。\n"
                        "     research/ 是探索區,可以被丟棄;生產碼依賴它,"
                        "研究一被殺掉生產就壞。\n"
                        "     反方向可以:research/ 底下的碼 import 生產資料層是允許的。\n"
                        "     要用到某段研究成果,把它移出 research/ 走六站,不是 import 它。"
                        % r)

        # legacy 清單:早於閘門的既有碼,豁免 R3 **整條**(兩半)。
        # 只豁免紅燈半的話,測試檔存在半照樣擋光既有碼 —— 一個 121 個檔案、
        # 0 個測試的既有 repo 裝上閘門後,每個既有檔案一被編輯就被 R3 第一半擋死,
        # 而 legacy 清單救不了(它豁免的不是那一半)。那讓清單在無測試的既有 repo
        # 幾乎是廢的(docs/adr/0006 的語意更新)。
        # 出口不變:補測試 → 從清單移除(R6 守著只減不增與刪檔排水);新檔案不受影響
        # (它不在凍結清單裡,入場券是「在上線 commit 的樹裡」,偽造不了)。
        # 放在 R8 之後:既有檔案被改成 import research 仍要被 R8 擋,legacy 不豁免那個。
        # **明確傳 `path=LEGACY_LIST`(工作樹)** —— 票 133 批一 ④ 之後,
        # 預設是 index,而**這一格兩個時點共用**:
        # 寫入時點沒有 index 這回事(該檔可能還沒 `git add`)。
        # 留成裸呼叫的話,行為會被預設值連帶換掉**而這一行一個字都沒動** ——
        # 「一個字不動」與「行為不動」在這裡分家,要的是後者。
        #
        # **票 133 批二 #10(選項 D)**:「在清單裡」不再等於「豁免成立」——
        # 那一筆還要在清單自己所載的 go-live 樹裡。判準與 R6 共用
        # (`legacy_entry_in_baseline`),不是複製一份。
        # **只呼叫一次** —— 下面紅燈半那一格直接用同一個 `legacy_ok`,
        # 不再讀第二次清單(兩次讀取之間來源可以不一致)。
        # **兩個時點都接這一道**:`at_commit` 在這一格沒有分歧。
        legacy_ok, legacy_blocked = legacy_exemption(r, path=LEGACY_LIST)
        if legacy_ok:
            return None
        if legacy_blocked:
            # 「驗不了」要出聲,而且要與「你少寫了測試」分得開(見 `_legacy_unverifiable`)。
            return legacy_blocked

        base = os.path.splitext(os.path.basename(r))[0]

        # research/ 底下在 research 站豁免 R3(探索不必先寫測試)。
        # 這不放寬資料完整性(DI)軸 —— DI 在 code-review 跑,而研究碼要進生產
        # 必得走六站、過 code-review,DI 那時照樣管(docs/adr/0011)。
        if (stage_def and stage_def.get("exempts_r3_in_scope")
                and _under_research(r)):
            return None

        # 豁免:票裡已宣告「不測」的模組(接縫裁決在 spec 階段就定了)。
        # 宣告來源是前一站的產物,不是這裡硬編碼;沒宣告就不豁免。
        # **時點要傳進去**(票 133 #11):提交時 `content` 為 None,
        # 判的必須是 index 那一份 —— 不傳的話它會讀工作樹,而那是另一份東西。
        if is_bare_package_marker(r, content, at_commit):
            return None

        untested, declared_in = ticket_untested_modules(load_feature(), ticket)
        if base in untested:
            note_exemption(exemptions, r, base, ticket, declared_in)
            return None

        # commit 時 ticket_id 已清空,改查紀錄並回頭驗票(見 logged_exemption_backed)
        if at_commit and logged_exemption_backed(r, base):
            return None

        # 候選只有一個來源(票 152 D1):`test_candidates()`,repo 根相對 posix 路徑。
        # Python 那三條在函式裡一個字不改;前半看存在、後半當接受集合,兩半同一組。
        cands = test_candidates(r, lang)
        cand_files = [os.path.join(ROOT, *c.split("/")) for c in cands]
        # R3 的另一半:紅燈紀錄。豁免的是**列在凍結清單裡的既有檔案**,
        # 不是「檔案已存在」—— 後者 agent 自己造得出來(建個空檔就進豁免集合),
        # 等於規則自帶開關。清單的入場券是「在機制上線 commit 的樹裡」,偽造不了。
        # 同步成品:與上游該 commit 的物件逐位元組相同 -> **R3 整條**責任在上游
        # (ADR F-0014、票 20)。
        #
        # 原本只豁免紅燈半,前半的正當性寫著「同步本來就會把測試一起帶過來」——
        # **那個前提對上游自己不出貨測試的檔案為假**:`g1_verify.py`、
        # `shadow_review.py`、`verify_gates.py` 在上游 `tests/` 就沒有對應檔案,
        # 再同步幾次都一樣。而下游沒有合法解:legacy 只減不增、
        # 自己補測試與「責任在上游」相衝、手寫豁免是自助。
        #
        # 判準是責任歸屬,不是方便:
        # **下游不得對進口成品要求比上游對自己更多的紀律。**
        # 而且這個窗會自己關 —— 上游哪天補了測試,sync 就把它帶下去,
        # 下游的 R3 前半自然成立,零下游動作。
        #
        # 邊界不變:漂移一個位元組就兩半都回來;沒有證的本地碼完全照舊;
        # **不碰 R2**(票 10);**不碰 R8**(它在前面,進口成品 import research 照樣擋)。
        # **必須解包。** `upstream_backed` 回的是 `(bool, reason)`,
        # 而 `(False, "…")` 在 `if` 裡**是真的** —— 忘了解包的話,
        # 每一個同步進來的檔案都會拿到豁免,fail-closed 整條翻成 fail-open,
        # 而測試全綠、訊息什麼都不說。這是簽名改動最貴的失敗方式(票 13 C)。
        # 來源綁**執行上下文**(票 133 #13,裁決 2026-09-23):
        #   提交 -> 判 **index** 那一份(要進這次 commit 的就是它)
        #   寫入 -> 維持工作樹(`upstream_backed` 的既有語意,一個字沒動)
        #
        # 量到的:舊版兩個時點都讀工作樹,於是
        #   工作樹=上游、index 漂移 -> **放行**,而進歷史的是漂移那一份;
        #   index=上游、工作樹漂移 -> **誤擋**,而要進 commit 的那一份確實等於上游。
        #
        # ⚠ **`None` 不得當成 `raw` 傳進去** —— `upstream_backed(raw=None)`
        # 的語意是「讀工作樹」,傳 `None` 會**意外啟動那條 fallback**,
        # 於是「取不到 index」變成「拿工作樹來比對」,方向正好相反。
        # 所以這裡先接住 `None`,**自己回一個不豁免的結果**。
        #
        # **不提前返回**(與 #11 同語意):#13 是**豁免**不是擋 ——
        # 取不到就不授予,仍交由後續的一般 R3 判定處理。
        if at_commit:
            _staged = staged_blob(r)
            if _staged is None:
                # **措辭只說「取不到」**:`staged_blob` 回 `None` 有兩種可能 ——
                # 目標不在 index,**或** git 本身執行失敗。
                # 從這裡分不出是哪一種,所以不斷言「它不在 index 裡」。
                prov_ok, prov_why = False, (
                    "無法取得 %s 的 index 內容 —— 判不出它是不是同步成品。" % r)
            else:
                prov_ok, prov_why = upstream_backed(r, raw=_staged)
        else:
            prov_ok, prov_why = upstream_backed(r)
        if prov_ok:
            # 編號不記路徑(票 116 B-8)。
            note_exemption(exemptions, r, base, ticket,
                           "F-0014",
                           reason="upstream-provenance")
            return None
        # **沿用上面那一次讀取的結果**(票 133 批二 #10)——
        # 原本這裡是第二次 `legacy_no_redlight(path=LEGACY_LIST)`,
        # 而**兩次讀取之間來源可以不一致**;共用一個結果,那個狀態就構造不出來。
        # 票 152 D2:支援語言但**形狀不符**(`src/main/java/X.kt`、`bin/tool.dart`)。
        # 走完既有豁免鏈仍沒有出口 ⇒ 擋。**不落入 P1** —— 它已被認定為支援語言,
        # 放行它等於讓「放錯目錄」變成繞過 R3 的方法。
        if not cands:
            return with_stage_def_source(
                "[R3/無配對規則] %s:%s 檔的位置不符合配對規則,找不到對應的測試檔位置。\n"
                "     期望的形狀:%s\n"
                "     若這支檔案確定不測:在本票宣告「%s %s」(票要先 commit),\n"
                "     那是合法出口;不要把檔案搬去規則看不到的地方。票號:%s"
                % (r, lang, _R3_SHAPE_HINT.get(lang, "(無)"),
                   _UNTESTED_PREFIX, base, ticket or "未設定"),
                at_commit)

        if not legacy_ok and any(os.path.exists(c) for c in cand_files):
            # 後半接受的位置必須與前半的 cands 完全相同,否則會出現通過前半、
            # 卡死後半、且無合法解法的死路。
            why = redlight_missing(base, cands, impl_rel=r, ticket=ticket, lang=lang)
            if why:
                return ("[R3/紅燈] %s:測試檔存在,但沒有合格的紅燈紀錄。\n"
                        "     %s\n"
                        "     先跑測試確認它在實作不存在時是紅的,再回來寫功能碼。" % (r, why))

        if not any(os.path.exists(c) for c in cand_files):
            # 提交時點附來源提示:這一格會不會擋,取決於 `exempts_r3_in_scope`,
            # 而那個欄位**這次是從 index 讀的** —— 人要知道自己在看哪一份定義。
            # 訊息列**候選第一條**,不寫死 Python 樣板(Python 的第一條就是原本那個字串)。
            return with_stage_def_source(
                "[R3] %s:找不到對應測試(%s),不可先寫功能碼。\n"
                "     請先寫測試、執行它、確認紅燈,再回來寫功能碼。票號:%s\n"
                "     若這不是原始碼(誤擋):把它的目錄加進 %s;\n"
                "     **不得退回白名單**(docs/adr/0003)"
                % (r, cands[0], ticket or "未設定", exemption_hint(r)),
                at_commit)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 影子模式(rollout 工具):裝進既有 repo 時先「不擋、只寫日誌」,量測誤擋率再晉升。
#
# 安全閥 SHADOW_MAX 住在 G1 保護的 ~/.claude/shadow-clamp.txt,gate.py **唯讀** ——
# agent 改不了它(乙案,ADR 0012)。控制項不可竄改,證據(shadow-log)可(F-057)。
#
# **fail-closed 方向**:安全閥缺席 / 讀不到 / 壞掉 → 影子**不生效**、照常擋。
# 往「閘門開著」倒,不往「影子開著」倒 —— 安全閥的故障不能變成閘門的關閉。
# ─────────────────────────────────────────────────────────────────────────────

SHADOW_CLAMP = os.path.join(os.path.expanduser("~"), ".claude", "shadow-clamp.txt")
SHADOW_STATE = os.path.join(ROOT, ".dev", "shadow.json")        # 本 repo 開沒開影子
SHADOW_LOG = os.path.join(ROOT, ".dev", "shadow-log.jsonl")     # 證據(可竄改,F-057)


def _parse_iso(s):
    try:
        return datetime.date.fromisoformat(s.strip())
    except Exception:
        return None


def read_shadow_clamp():
    """讀安全閥。回傳 date 或 None。**任何問題一律回 None(影子不生效)。**

    用 `utf-8-sig`:PowerShell 的 Set-Content -Encoding utf8 寫的是帶 BOM 的 UTF-8,
    clamp 檔第一個位元組是 \\ufeff。用 utf-8 讀、哪天 BOM 黏上鍵名 → 解析失敗 →
    fail-closed → 影子永遠開不了,而所有訊息都說「照常擋,正常」——
    fail-closed 系統的故障是隱形的,輸入端的坑要在進門前排掉(使用者指出)。

    格式:恰好一行 `SHADOW_MAX=<ISO 日期>`;# 註解、空行忽略。多行或壞掉 → None。
    """
    try:
        lines = io.open(SHADOW_CLAMP, encoding="utf-8-sig").read().splitlines()
    except Exception:
        return None
    vals = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("SHADOW_MAX="):
            vals.append(_parse_iso(line.split("=", 1)[1]))
        else:
            return None          # 不認得的行 -> 壞掉 -> fail-closed
    if len(vals) != 1 or vals[0] is None:
        return None
    return vals[0]


def shadow_active(today=None):
    """影子現在生效嗎。回傳 bool。

    生效條件全部要成立:安全閥合法、本 repo 宣告了影子、今天 <= min(兩個到期日)。
    任一缺席 -> False -> 照常擋。
    """
    today = today or datetime.date.today()
    clamp = read_shadow_clamp()
    if clamp is None:
        return False
    try:
        st = json.load(io.open(SHADOW_STATE, encoding="utf-8"))
        until = _parse_iso(st.get("until", ""))
    except Exception:
        return False
    if until is None:
        return False
    return today <= min(clamp, until)


def _same_path(a, b):
    """兩個路徑指的是不是同一個地方。**正規化分隔符與大小寫再比。**

    指標檔寫的是 `UPSTREAM_ROOT=C:/projects/agent-gates`(正斜線,由人手維護),
    而 `ROOT` 在 Windows 上是反斜線。不正規化的話,錨在它**唯一該生效的 repo**
    上永遠比不中 —— 而那個失效是**靜默**的:規則還在、還被呼叫、永遠回「沒事」。
    那正是 F-042 家族(守衛的「不在」與守衛的「放行」長得一模一樣)。
    """
    try:
        return (os.path.normcase(os.path.abspath(a)) ==
                os.path.normcase(os.path.abspath(b)))
    except Exception:
        return False


def upstream_shadow_violation():
    """**上游 repo 不得處於影子狀態。** 回 `(違規訊息 or None, 說明 or None)`。

    票 89 第 1 條(來源:`docs/audits/2026-08-28-f110-inventory.md` 第 1 條)。

    ## 要防的事

    `.dev/shadow.json` 存在 -> `shadow_active()` 為真 -> 整個上游閘門
    **從「擋」退回「只記不擋」**。而它不會有任何跡象:
    **那不是錯誤狀態,那是影子模式的正常狀態。**
    票 49 第一階段(R7 攔截帳本)整個建立在「上游全程 enforce」這個前提上 ——
    這一項一旦被好心補上,那本帳從此一筆都不會再長,而它看起來仍然正常。

    `docs/machine-init.md` 第 3 項與 `docs/handover/2026-09-11.md` 那一格
    都逐字寫了「不會有東西叫」。**本函式就是那個「東西」。**

    ## 為什麼不給它一個 R 編號

    R 系列問的是「**這一次寫入 / 這一個檔案**允不允許」—— 逐檔、逐次。
    本條問的是「**這個 repo 現在的狀態下,閘門還算不算數**」,
    與 `authoritative_layer()` 那個通知同一類:**前提,不是規則**。
    硬塞一個 R 編號會讓 `rule_codes()` 多出一條逐檔規則,而它不是那種東西。

    ## 錨,以及它宣告的守備範圍

    錨是 `read_upstream_root() == ROOT`。**它擋得住「好心補上」,
    擋不住「決定要關掉」** —— `~/.claude/upstream-roots.txt` 目前沒有 G1 保護,
    改一行就能讓本條對本 repo 失效。

    **那是宣告的守備範圍,不是缺陷。** 「好心補上」的形狀是:換機器時逐項對照
    備份清單,而一個**刻意不存在**的檔案與一個**忘記複製**的檔案在清單上
    長得一模一樣,於是把它建起來 —— 那個人不會去改錨,他根本不知道有這條規則。
    已知缺口有票號(**票 89 自己**),出口是第二階段(git 背書的錨,時鐘 9/11)。

    ## 三個分支,以及為什麼中間那個不能反過來

    - **錨讀不到** -> **不擋,但出聲**。fail-closed 會擋掉每一個沒有
      `upstream-roots.txt` 的下游(那在下游是常態缺席),那是災難;
      fail-open 則是靜默失效。**印一行**把靜默拿掉,而不引入誤擋。
    - **錨讀得到但不是本 repo** -> **放行,而且不出聲**。
      `shadow.json` 存在是 ADR 0012 設計的**合法狀態**;
      一條「一律擋」的規則會在三天後擋到每一個開了影子的下游,
      **而它會讓正控全綠** —— 所以反控是硬條件,不是加分項。
    - **錨指向本 repo 且檔案在** -> **擋**。

    沒有 `shadow.json` 時**兩個方向都安靜** —— 一個每次都印的提醒
    會訓練人忽略它(F-031),而那時本來就沒有事情要說。
    """
    if not os.path.exists(SHADOW_STATE):
        return None, None

    root = read_upstream_root()
    if root is None:
        return None, (
            "[六站閘門/未生效] 這個 repo 有 %s,而讀不到上游錨 %s ——\n"
            "     「上游不得處於影子狀態」這條檢查**未生效**,本次沒有判定。\n"
            "     (不擋:錨在下游是常態缺席,擋了會擋掉每一個下游。\n"
            "      印這一行是因為靜默失效與「檢查過沒事」長得一模一樣。)\n"
            % (rel(SHADOW_STATE), rel(UPSTREAM_ROOTS)))

    if not _same_path(root, ROOT):
        return None, None

    return (
        "[六站閘門/上游影子] 上游 repo 出現 %s ——\n"
        "     整個閘門會從「擋」退回「只記不擋」,而那不是錯誤狀態,\n"
        "     是影子模式的正常狀態,所以除了這一行以外沒有東西會說。\n"
        "     票 49 的 R7 攔截帳本建立在「上游全程 enforce」上:\n"
        "     這個檔存在的每一分鐘,那本帳都不會成長,而它看起來仍然正常。\n"
        "     上游錨:%s = %s\n"
        "     這個檔在上游是**刻意不存在**的 —— 見 docs/machine-init.md 第 3 項。\n"
        % (rel(SHADOW_STATE), rel(UPSTREAM_ROOTS), root)), None


def rule_of(msg):
    """從擋下訊息取規則代號(R\\d+)。取不到回 '?'。"""
    m = re.search(r"\[(R\d+)", msg or "")
    return m.group(1) if m else "?"


def tag_enforce(msg):
    """正式(非影子)擋下時,在規則代號後插入 `[enforce]` 狀態標示。

    **要求:從任何一次攔截訊息就能讀出「現在是影子還是正式」,不必查檔案。**
    影子側的狀態軌跡在 shadow-log 的 `verdict=would-block`(證據落在檔案);
    正式側沒有檔案軌跡 —— 若訊息不自帶標示,兩者在終端機上長得一樣,
    「閘門到底在擋還是在放」只能靠翻 .dev/ 才知道。所以正式標示必須進訊息本身。
    只在**影子有替代分支的那些出口**套用(那些點才有影子/正式之分);
    fail-closed 與掛載點錯誤永遠擋、不受影子左右,不在此列。
    規則代號可能是 `[R2]` 或 `[R2/commit]`,標示插在該括號之後。
    """
    if not msg:
        return msg
    m = re.search(r"\[R\d+[^\]]*\]", msg)
    if m:
        return msg[:m.end()] + "[enforce]" + msg[m.end():]
    return "[enforce] " + msg


# ── 指令指紋(票 68)────────────────────────────────────────────────────
#
# **記指紋,不記原文。** 三個各自獨立的理由:
#   1. 指令原文含路徑,而路徑含使用者名、專案名、真實資料夾名(F-082 / F-085 那族)
#   2. `shadow-log.jsonl` **不進版控**,靠週級人工備份 ——
#      備份會被複製到別處,而複製讓洩漏面跟著擴散
#   3. 它是 G1 的保護對象 —— **一個檔案越難刪改,往裡面寫東西就越要保守**
#
# 由來:R7 202 筆裡有 72 筆判不出真陽/誤報,因為紀錄裡沒有指令。
# **本欄救不了那 72 筆**(它們的指令已經不存在),它是為下一次評估而做的。

CMD_VERB_UNKNOWN = "<其他>"

# **認得的動詞,枚舉。** 認不得就記 `CMD_VERB_UNKNOWN`,不照抄第一個 token ——
# 那個 token 本身可能就是路徑(`"C:/…/app.exe" run`),照抄等於把
# 「不記原文」讓掉一半。
#
# **這不是退回白名單。** CLAUDE.md 那條講的是**閘門**(列出不管的、其餘全擋);
# 這裡是**輸出的遮罩**,而遮罩的 fail-closed 方向是**少講** ——
# 所以 deny-by-default 才是對的方向,同 `leak-patterns.txt` 檔頭自己註明的
# 「方向與其他清單不同」。漏一個動詞的代價是少一格資訊;多印一個的代價是洩漏。
CMD_VERBS = frozenset("""
    python python3 py pip pytest node npm npx
    git gh
    cd ls cat head tail grep find wc sed awk diff sort uniq od
    echo printf touch cp mv rm mkdir chmod ln
    sh bash pwsh powershell
    curl wget tar zip unzip
    set-content out-file add-content new-item remove-item copy-item move-item
    get-content get-childitem select-string test-path
""".split())


def command_verb(command):
    """指令的第一個 token,**只在它是認得的動詞時才回傳它本身**。"""
    parts = (command or "").strip().split()
    if not parts:
        return None
    head = parts[0].strip().lower()
    return head if head in CMD_VERBS else CMD_VERB_UNKNOWN


def log_shadow(msg, at_commit, command=None):
    """把一筆『本該擋』寫進 shadow-log(證據)。append-only。

    `command` 給得出來時,額外記**指紋**(sha256 / 動詞 / 長度),**不記原文**。

    **給不出來時三個欄位一律缺席,不填 `N/A`** —— `N/A` 是一個值,
    而值會被統計、被比對、被當成「有記錄」。R1–R6 的觸發物是檔案寫入不是指令,
    **不要為了欄位齊整而編造一個指令**(票 68)。
    """
    rec = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "rule": rule_of(msg), "at_commit": at_commit,
           "verdict": "would-block",
           "message": (msg or "").splitlines()[0] if msg else ""}
    rec.update(cmd_fingerprint(command))
    try:
        _append_jsonl(SHADOW_LOG, rec)
    except Exception:
        pass
    return rec


# ── 攔截帳本(票 49 第一階段)──────────────────────────────────────────
#
# **`gate-exemptions.jsonl` 是豁免帳本,不是攔截帳本。** `log_exemptions()`
# 第一行是 `if not bucket: return`,而 `bucket` 是「這次判定**用到的豁免**」——
# 空的就直接返回,**而沒有動用任何豁免的單純攔截是最常見的那一種**。
# 它回答的是「哪些後門被走過」,不是「閘門今天攔了幾次、攔了什麼」。
#
# R7 更極端:enforce 分支只有 `_err`,**一筆都不寫**。上游沒有 `shadow.json`
# → 全程 enforce → **每天在產生無紀錄的攔截**。而 9/15 那份 0.0% 假陽率是拿
# 量化的影子紀錄算的,**上游的 R7 誤擋結構上不可能進入那個母體**。
#
# **不併進 `gate-exemptions.jsonl`,兩個理由都是硬的:**
#   1. **schema 不相容** —— `exemption_record()` 的鍵是豁免形狀的
#      (`file` / `module` / `declared_in` / `reason`),全部來自 `ex` 那個豁免物件。
#      一次 R7 攔截**沒有 `file`**(它的觸發物是指令),四個鍵全部填不出來。
#   2. **會弄壞 `ledger_verify` 的鏈驗證** —— 那支工具逐筆讀
#      `content_hash` → `result_hash` 串成鏈、逐段驗接續(v2 的存在理由)。
#      插進一筆沒有這兩個欄位的紀錄,鏈就斷在那裡,而那條鏈是
#      票 58 / 票 47 三次有界突變的收尾依據。
#
# > **把兩種語意塞進同一個檔,省下的是一個檔名,付出的是一支已經在用的驗證工具。**
#
# **不進版控**(裁決 2026-08-26),改列進控制檔備份清單第 10 處。三個理由:
# (a) `message` 全文含本機路徑,而開源在即 → 進版控等於天天撞 `leak_scan`,
#     那不是「記了」是「記了但推不上去」,**而它看起來像有**;
# (b) 誤擋頻率未知,大量 diff 噪音會讓人先關掉紀錄,再也量不到頻率 ——
#     **它要量的東西,正是會導致它被關掉的東西**;
# (c)「換機器會沒」該由備份解決,**不該用版控代替備份**。
# 這不是永久裁定:日後要進版控,前置是 `message` 先做路徑遮罩。

INTERCEPT_LOG = os.path.join(ROOT, ".dev", "intercepts.jsonl")   # 證據(基底檔名)
INTERCEPT_SUMMARY = os.path.join(ROOT, ".dev", "intercepts-summary.jsonl")

# 保留原始紀錄的月數:**當月 + 前一月**。
# 這是**推導出來的,不是挑的**:只留當月的話,每月 1 號手上幾乎沒有原始資料;
# 留到前一月,則任何時點都保證**至少有一個完整日曆月**可分析。
# **它是滿足「任何時點 ≥1 完整月」的最小值。**
# 特別寫出推導,是因為這條線上剛出過事 —— `F-124`:`MAX_FALSE_POSITIVE_RATE
# = 0.05` 至今查不到出處,而它靠**被引用**取得權威。
# **一個沒有推導的常數,寫下的當天就開始變成傳說。**
INTERCEPT_KEEP_MONTHS = 2

# 摘要裡收容「沒有指令」那些紀錄的鍵。
# **與紀錄層面的規矩方向相反,而那是刻意的**:紀錄層面缺席不填 `N/A`
# (值會被統計、被當成「有記錄」);摘要**是統計**,漏掉它們會讓
# `sum(by_verb) < count` 而沒有人看得出差額去了哪。
CMD_VERB_ABSENT = "<無指令>"

# 量測紀錄的 `outcome`(票 158 A3 之二)。**讀取端一律以這一格判斷是不是量測**,
# 不以 `rule` —— 量測的 `rule` 也填 `R7`(它量的是 R7 的放行出口)。
OUTCOME_UNDECIDABLE_PASS = "passed-undecidable"


def cmd_fingerprint(command):
    """指令的指紋三欄(票 68)。給不出來時回**空 dict**,不是三個 `N/A`。

    抽成函式是為了讓影子側與 enforce 側**算的是同一組欄位** ——
    9/15 評估要把兩邊的樣本合起來看,而兩份各自算的欄位會各自漂移
    (`F-125` 的形狀:同一個參數在兩處各自演化,而沒有東西會說話)。
    """
    if not command or not command.strip():
        return {}
    raw = command.encode("utf-8", "replace")
    # **不加鹽**:同一條指令在不同 repo 要對得起來。它是指紋不是密碼。
    return {"cmd_sha256": hashlib.sha256(raw).hexdigest(),
            "cmd_verb": command_verb(command),
            "cmd_len": len(command)}


def intercept_path(month):
    """某個月的攔截帳本路徑:`intercepts.jsonl` → `intercepts-2026-08.jsonl`。

    **月檔名從基底常數推出來,不另外寫一個常數** —— 測試與換機器的隔離
    只要蓋住 `INTERCEPT_LOG` 就蓋住整族,不必知道輪替怎麼命名。
    """
    stem, ext = os.path.splitext(INTERCEPT_LOG)
    return "%s-%s%s" % (stem, month, ext)


def _intercept_months():
    """磁碟上現有的月檔:`{"2026-08": 路徑}`。

    摘要檔(`intercepts-summary.jsonl`)**對不上這個形狀**,所以不會被當成
    月檔再滾一次 —— 那會把長期訊號吃掉,而且無聲。
    """
    stem, ext = os.path.splitext(INTERCEPT_LOG)
    pat = re.compile(r"^%s-(\d{4}-\d{2})%s$"
                     % (re.escape(os.path.basename(stem)), re.escape(ext)))
    folder = os.path.dirname(INTERCEPT_LOG) or "."
    out = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        m = pat.match(name)
        if m:
            out[m.group(1)] = os.path.join(folder, name)
    return out


def _kept_months(now):
    """保留期內的月份集合。

    **用月序號減,不用天數減** —— 「今天減 30 天」在 2 月與 8 月給出不同答案,
    而跨年時「月份減一」會算出第 0 月。兩個坑都在這一行裡排掉。
    """
    n = now.year * 12 + (now.month - 1)
    out = set()
    for back in range(max(1, INTERCEPT_KEEP_MONTHS)):
        y, m = divmod(n - back, 12)
        out.add("%04d-%02d" % (y, m + 1))
    return out


def _summarised_months():
    """已經滾成摘要的月份。**滾動因此可以重跑而不重複計數** ——
    摘要寫成了但刪檔失敗時就會重跑。"""
    out = set()
    try:
        with io.open(INTERCEPT_SUMMARY, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("month"):
                    out.add(rec["month"])
    except (IOError, OSError):
        pass
    return out


def _summarise_month(month, path, now):
    """一個月檔 → **每條規則一行**摘要。

    **明寫的取捨:滾動會丟掉個別紀錄的 `message` 全文與 `cmd_sha256`。**
    所以要拿來分類的月份,**必須在它被滾掉之前處理** ——
    這是一個真的損失,不是無痛壓縮。

    **量測不是攔截**(票 158,Jeff 2026-10-26 裁 B):`outcome` 是
    `passed-undecidable` 的紀錄是放行時記的量測,與攔截寫同一本帳。
    算進 `count` 的話,R7 的攔截數會被放行次數灌水,而滾動之後再也分不開。
    所以 `count` / `by_verb` 只數攔截,量測另進同一規則那一行的 `metered` 格,
    滾動後仍看得到。**一律以 `outcome` 判,不以 `rule` 判**;
    沒有 `outcome` 的舊紀錄照原方式當攔截。某規則當月只有量測時,
    那一行 `count` 是 0 —— 量測仍要有一行可以住。
    """
    tally = {}
    try:
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") == "summary":
                    continue
                slot = tally.setdefault(rec.get("rule") or "?",
                                        {"count": 0, "by_verb": {}, "metered": {}})
                verb = rec.get("cmd_verb") or CMD_VERB_ABSENT
                if rec.get("outcome") == OUTCOME_UNDECIDABLE_PASS:
                    m = slot["metered"].setdefault(OUTCOME_UNDECIDABLE_PASS,
                                                   {"count": 0, "by_verb": {}})
                    m["count"] += 1
                    m["by_verb"][verb] = m["by_verb"].get(verb, 0) + 1
                    continue
                slot["count"] += 1
                slot["by_verb"][verb] = slot["by_verb"].get(verb, 0) + 1
    except (IOError, OSError):
        return []
    stamp = now.isoformat()
    return [{"kind": "summary", "month": month, "rule": rule,
             "count": s["count"], "by_verb": s["by_verb"],
             "metered": s["metered"], "rolled_at": stamp}
            for rule, s in sorted(tally.items())]


def roll_intercepts(now=None):
    """把超過保留期的月檔滾成摘要,**原始刪除**。回傳被滾掉的月份。

    **這是構造,不是排程或紀律** —— 在 `log_intercept()` 寫入前跑,
    所以沒有「要記得去整理」這件事。

    為什麼一定要有(核准附加條件 a,**必做不是可選**):它 append-only、
    不進版控,而 **enforce 下誤擋是常態**,所以它會一直長;而它是備份清單
    第 10 項、要**手動複製**到新機器 —— **一個越來越難複製的檔案,
    最後會被跳過。** 這是 `F-031` 的形狀換一個地方出現:F-031 是被煩到
    關掉規則,本則是被煩到跳過備份。**受害者不同,而後者不會有人發現**
    (規則被關掉時大家都知道;備份沒複製到,要到需要它的那天才知道)。

    **摘要不刪**:一行約 100 bytes、一年 12 行,不會成為複製的障礙,
    而它是「誤擋頻率隨時間怎麼變」唯一的長期訊號。
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    keep = _kept_months(now)
    done = _summarised_months()
    rolled = []
    for month, path in sorted(_intercept_months().items()):
        if month in keep:
            continue
        if month not in done:
            for rec in _summarise_month(month, path, now):
                _append_jsonl(INTERCEPT_SUMMARY, rec)
        os.remove(path)
        rolled.append(month)
    return rolled


def log_intercept(msg, command=None, at_commit=False, now=None, fields=None, status=None):
    """把一筆**真的擋下來**的攔截寫進當月帳本。append-only。

    欄位沿用票 68 已經定案的指紋三欄(`cmd_sha256` / `cmd_verb` / `cmd_len`),
    **不發明新的** —— 影子側與 enforce 側因此可以用同一組欄位對帳,
    9/15 評估時兩邊的樣本能合併看。**不記指令原文**(票 68 的裁決)。

    `message` 記**全文**(`log_shadow` 只記第一行):分類時要判「擋得對不對」,
    而**規則碼判不出來** —— 票 31:114 已經記過這一格,帳本存的是 `blocked_by`
    規則碼、不是訊息全文,於是判不出是哪一種擋。

    **失敗方向:記不下來仍然擋,但要多印一行說帳本壞了。**
    方向與 `log_exemptions` 相反、結論相同:那邊是「記不下來的豁免不算數」,
    所以 `SystemExit(2)`;這邊本來就要擋,所以**不改判定** ——
    但**不得靜默**,否則「擋了但沒記」會安靜發生,而那正是本票要消掉的東西。
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rec = {"ts": now.isoformat(), "rule": rule_of(msg),
           "at_commit": bool(at_commit)}
    rec.update(cmd_fingerprint(command))
    rec["message"] = msg or ""
    # 票 175 丁(設計 (ii)):`fields` 併入結構化欄位;`status` 是 list 時,寫入成功 append True、失敗 append False
    # 並改印「阻擋紀錄未寫入」。兩者都不帶 ⇒ 行為與輸出和之前完全相同(R7 既有呼叫點不帶)。
    if fields:
        rec.update(fields)

    # 整理失敗**不得吃掉這一筆** —— 記錄比整理重要。但也不得無聲:
    # 沒被收掉的月檔會一直長,而那正是輪替要防的事。
    try:
        roll_intercepts(now=now)
    except Exception as e:
        _err("[閘門/帳本] 攔截帳本輪替失敗(%s):%s\n"
             "     這一筆仍然會記 —— 記錄比整理重要。但舊月檔沒有被收掉,\n"
             "     它會一直長,而一個越來越難複製的檔案最後會被跳過。\n"
             % (rel(INTERCEPT_LOG), e))

    path = intercept_path(now.strftime("%Y-%m"))
    try:
        _append_jsonl(path, rec)
    except Exception as e:
        if status is not None:
            status.append(False)
            _err(u"[閘門/帳本] 阻擋紀錄未寫入(%s):%s —— 判定與結束碼不受影響。\n" % (rel(path), type(e).__name__))
            return rec
        _err("[閘門/帳本] 攔截無法記帳(%s):%s\n"
             "     **這次仍然擋** —— 記錄失敗不改判定,下面那條才是判定結果。\n"
             "     但這一次攔截沒有留下紀錄:R7 的誤擋率因此少一個樣本,\n"
             "     而 9/15 轉正要靠它。\n" % (rel(path), e))
        return rec
    if status is not None:
        status.append(True)
    return rec


# 量測紀錄的 `message`:**固定短語**,不帶指令原文、路徑、引數、環境變數值。
UNDECIDABLE_PASS_MESSAGE = "R7 不可判定直譯器呼叫放行（量測）"


def log_undecidable_pass(command, now=None):
    """量測:R7 **看不出寫入**而放行了一支直譯器呼叫(票 158 A3 之二)。

    ADR 0008〈使用登記〉原本是一句話,從這裡起有機制在數:放行時記一筆,
    `outcome = passed-undecidable`,寫進攔截帳本的同一個月檔、跟著同一套滾動。

    **量測只是量測,不是證據** —— 帳本在 `.dev/`,agent 寫得動。
    它回答「這條出口實際被走了幾次、走的是哪類直譯器」,不證明任何一次呼叫無害。

    欄位是封閉的:指紋三欄(沿用 `cmd_fingerprint()`,雜湊是完整 64 碼)、
    直譯器名(`cmd_verb` 給不出來時另記 `cmd_interpreter`)、第一個非旗標引數的
    **basename**(只有檔名,不含目錄)。**不記完整指令或完整路徑。**

    **記不下來不改判定**:放行照樣放行;吞掉例外,只多印一行。
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    name, target = undecidable_interpreter_call(command)
    rec = {"ts": now.isoformat(), "rule": "R7", "at_commit": False}
    rec.update(cmd_fingerprint(command))
    if name and rec.get("cmd_verb") != name:
        rec["cmd_interpreter"] = name
    if target:
        rec["cmd_target_basename"] = target
    rec["outcome"] = OUTCOME_UNDECIDABLE_PASS
    rec["message"] = UNDECIDABLE_PASS_MESSAGE
    try:
        roll_intercepts(now=now)
    except Exception as e:
        _err("[閘門/帳本] 攔截帳本輪替失敗(%s):%s —— 量測仍照記。\n"
             % (rel(INTERCEPT_LOG), e))
    path = intercept_path(now.strftime("%Y-%m"))
    try:
        _append_jsonl(path, rec)
    except Exception as e:
        _err("[閘門/帳本] 量測無法記帳(%s):%s —— 放行不受影響。\n" % (rel(path), e))
    return rec


def mode_hook():
    """agent 前哨:讀 PreToolUse JSON。

    **以位元組讀取,明確用 utf-8 解碼。** `json.load(sys.stdin)` 在 Windows 上
    會用主控台編碼(cp950)去解,payload 裡的中文路徑當場壞掉,json 報
    `Invalid \\escape`,而原本的 `except: return 0` 把它吞成放行 ——
    **整個前哨層因此靜默失效,一整輪沒有擋過任何東西**,而測試全綠、
    pre-commit 照常擋,沒有任何跡象。見 F-042。

    餵給規則的是 `content_after_edit()` 算出的**編輯後整檔結果**,不是
    `new_string` 那個片段(票 07 / F-046)。那一行是那張票的根因所在。
    """
    try:
        payload = parse_hook_payload(sys.stdin.buffer.read())
    except Exception as e:
        # fail-closed:讀不懂輸入不代表沒事。payload 形狀或編碼一變就靜默關閉,
        # 那是最廉價的繞法,而且沒有人會發現。
        _err("[六站閘門/fail-closed] 讀不懂 PreToolUse 輸入(%s)—— 一律擋下。\n" % e)
        return 2
    # **票 89:在任何規則之前。** 影子開著的那段期間,agent 的每一次寫入
    # 都已經不受 enforce 保護了 —— 等到 commit 才說已經太晚。
    up_v, up_note = upstream_shadow_violation()
    if up_note:
        _err(up_note)
    if up_v:
        _err("[六站閘門/前哨] %s" % up_v)
        return 2

    ti = payload.get("tool_input") or {}

    # R7 —— Bash/PowerShell 的寫入一律收口回檔案工具。
    # 這一格在維度 5 盤點之前是**零涵蓋**,而零涵蓋不會產生任何訊號:
    # 沒有規則被評估,就沒有規則會出錯(F-039)。
    command = ti.get("command")
    if isinstance(command, str) and command.strip():
        # R11 的 Shell 類(票 158 C0-3):在 R7 與影子分支之前硬擋 —— 不受影子豁免,
        # 也不經過 R7 的許可前綴與 `.dev/` 許可目標(見 F-0017 補充節)。
        # **不套 sentinel_footer()**:那句「繞過前哨仍會在 commit 被擋」對 R11 是假的,
        # 繞過前哨就沒有第二道。
        r11 = shell_stage_card_violation(command)
        if r11:
            _err("[六站閘門/前哨] %s\n" % tag_enforce(r11))
            return 2
        msg, r7_exit = _bash_write_verdict(command)
        if not msg and r7_exit == R7_EXIT_UNDECIDABLE:
            # 量測(票 158 A3 之二):只在這條出口、只對直譯器呼叫記。
            # 出口種類由判定本體給,這裡不重判;許可前綴放行的走不到這條出口。
            # `check()` 與 `verify_gates` 不記 —— 只有前哨才有「真的有人要跑」這個事件。
            # 記帳的任何失敗都不得改變放行結果。
            try:
                if undecidable_interpreter_call(command)[0]:
                    log_undecidable_pass(command)
            except Exception:
                pass
        if msg:
            if shadow_active():
                # **只有這個呼叫點給得出 command** —— R7 是唯一以指令為觸發物的規則。
                # 其餘兩處(檔案寫入前哨、pre-commit)手上沒有指令,欄位缺席是對的。
                log_shadow(msg, at_commit=False, command=command)
                return 0
            # **記在 `_err` 之前**,而且刻意如此:記不下來要能影響輸出。
            # 放在後面的話,「擋了但沒記」與「擋了也記了」在終端機上長得一樣,
            # 而前者正是本票(49)要消掉的東西 —— 這一格是 R7 在 enforce 下
            # 唯一的紀錄,9/15 轉正的誤擋率要靠它才估得出來。
            log_intercept(msg, command=command)
            # **不套 sentinel_footer()**:那句話說「繞過前哨仍會在 commit 被擋」,
            # 對 R7 是假的 —— commit 看不到工具呼叫,只看得到 staged 檔案。
            # 宣稱有第二道而實際沒有,比沒有第二道更危險(ADR 0008)。
            _err(
                "[六站閘門/前哨] %s\n"
                "(R7 只活在前哨:commit 看得到檔案內容,看不到你用什麼工具寫的。\n"
                " 繞過前哨就沒有第二道了 —— 見 docs/adr/0008)\n" % tag_enforce(msg))
            return 2
        return 0

    path = ti.get("file_path") or ti.get("notebook_path") or ""
    if not path:
        return 0
    # 片段 -> 編輯後的整檔結果。算不出來時是 None(不是空字串):
    # 各規則自己退回磁碟現況,讀不到才 fail-closed。
    content = content_after_edit(path, ti)
    mounts = mount_violations_cached()
    if mounts:
        _err("[六站閘門/前哨] skill 掛載點有問題,先修好再繼續 —— "
                         "你可能正照著被覆蓋過的指令工作:\n")
        for m in mounts:
            _err("  %s\n" % m)
        return 2

    # R11 只在前哨評估,pre-commit 不判它:提交時分不出站牌是誰改的,
    # 而合法修改者是使用者本人(見 F-0017,比照 ADR 0008)。
    # 在 `check()` 與影子分支之前硬擋 —— 不受影子豁免(票 158 Q-D)。
    # **不套 sentinel_footer()**:那句「繞過前哨仍會在 commit 被擋」對 R11 是假的,
    # 繞過前哨就沒有第二道。
    r11 = stage_card_violation(path)
    if r11:
        _err("[六站閘門/前哨] %s\n" % tag_enforce(r11))
        return 2

    # 豁免在**判決之後**才記帳,而且只在強制點記 —— 這裡才有「真的有人要寫」
    # 這個事件。content 一併帶進去,讓「這次寫入到底改不改得動位元組」
    # 在帳本裡看得見(票 08)。
    used = []
    msg = check(path, content, exemptions=used)
    if msg and _check_is_advisory():
        # 刪規則輪:這個位置是 `check()` 的出口,而 `check()` 只住降級組 ⇒ 印提示、照常放行。
        # 不進影子日誌(裁決 b);豁免帳本照記,判定訊息記在 `advisory` 欄(裁決 a)。
        # 檔案工具這條路在 `check()` 之後沒有別的硬擋 —— 保留的硬擋都排在它前面。
        _err(_advisory_text([msg]))
        log_exemptions(used, verdict=None, at_commit=False, content=content,
                       tool=payload.get("tool_name"), advisory=msg)
        msg = None
        used = []
    if msg:
        if shadow_active():
            log_shadow(msg, at_commit=False)
            return 0
        log_exemptions(used, verdict=msg, at_commit=False, content=content,
                       tool=payload.get("tool_name"))
        _err("[六站閘門/前哨] %s\n%s\n" % (tag_enforce(msg), sentinel_footer()))
        return 2
    log_exemptions(used, verdict=None, at_commit=False, content=content,
                   tool=payload.get("tool_name"))

    # 沒被擋也要有機會發現權威層不在 —— 只在擋下時才講的話,
    # 一個從來沒違規的 repo 永遠學不到它只有一道防線。每 session 至多一次。
    installed, detail = authoritative_layer()
    if not installed and _should_renotice():
        _err("%s\n" % not_installed_notice(detail))
    return 0


def _should_renotice():
    """權威層未安裝的提醒節流:每 4 小時至多一次。

    每次工具呼叫都印會被當成背景噪音而被濾掉 —— 那等於沒印(F-031:
    壞掉的訊號會訓練人忽略訊號)。標記檔屬**快取**類:刪掉只是再提醒一次,
    不影響任何判定,所以放 .cache/ 不進版控。
    """
    marker = os.path.join(ROOT, ".cache", "authoritative-layer-notice")
    try:
        if os.path.exists(marker) and (time.time() - os.path.getmtime(marker)) < 4 * 3600:
            return False
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        io.open(marker, "w", encoding="utf-8").write("")
    except Exception:
        return True   # 節流機制壞掉 -> 寧可多印,不要漏印
    return True


def skill_mirror_violations(canon_dir, mirror_dirs):
    """R4 —— **一條規則,依當下佈局分支**。

    本體已下沉 redlight.py(票 146 方向 B)。
    """
    return _redlight().skill_mirror_violations(canon_dir, mirror_dirs)


def _skills_mtime():
    """正典 skill 目錄的最新修改時間。讀不到回 None —— 呼叫端據此重算,不沿用。"""
    canon = os.path.join(ROOT, ".agents", "skills")
    try:
        newest = os.path.getmtime(canon)
        for name in os.listdir(canon):
            p = os.path.join(canon, name, "SKILL.md")
            if os.path.exists(p):
                newest = max(newest, os.path.getmtime(p))
        return newest
    except Exception:
        return None


def _mount_violations_uncached():
    """實際執行掛載點檢查(R5 的兩項)。

    ⚠ **這是前哨那條鏈**(`mode_hook` → `mount_violations_cached` → 本函式),
    所以**兩支都必須明確傳 `path`**(工作樹)—— 票 133 批一 ⑤ 改了
    `check_to_spec_override` 那半、⑥ 補上 `check_third_axis_mount` 那半。
    兩支的預設都是 index,而前哨時點沒有 index 這回事。
    留成裸呼叫的話,整條前哨鏈的行為會被預設值連帶換掉**而這一行一個字都沒動**:
    「一個字不動」與「行為不動」在這裡分家,要的是後者。
    """
    return check_third_axis_mount(
        path=os.path.join(ROOT, *CANON_CODE_REVIEW_REL.split("/"))
    ) + check_to_spec_override(
        path=os.path.join(ROOT, *TO_SPEC_CANON_REL.split("/")))


def mount_violations_cached():
    """以工作階段為單位的掛載點檢查。

    覆蓋只可能來自外部更新指令 —— 那是離散事件,不是編輯中途會發生的事,
    所以用 skill 目錄的修改時間當失效條件,未變動就沿用上次結果。

    **失效判斷本身出錯時一律重算**:讀不到修改時間、或修改時間比快取還舊
    (時鐘回撥、檔案被還原)都重算。快取的 fail-open 形狀就是「拿不準就用舊值」。
    """
    now = _skills_mtime()
    cached = None
    try:
        with io.open(MOUNT_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
    except Exception:
        cached = None

    if (now is not None and cached
            and isinstance(cached.get("mtime"), (int, float))
            and now == cached["mtime"]):
        return list(cached.get("violations") or [])

    violations = _mount_violations_uncached()
    if now is not None:
        try:
            os.makedirs(os.path.dirname(MOUNT_CACHE), exist_ok=True)
            with io.open(MOUNT_CACHE, "w", encoding="utf-8") as f:
                json.dump({"mtime": now, "violations": violations}, f, ensure_ascii=False)
        except Exception:
            pass
    return violations


def mode_hook_would_block_on_mounts():
    """前哨是否應因掛載點問題而擋下。抽成述詞,讓它可被直接斷言 ——
    走 subprocess 抓 stderr 等於在測進入點分派,那已裁決不測。"""
    return bool(mount_violations_cached())


def check_skill_copies():
    """以本 repo 的實際路徑呼叫 R4。"""
    return skill_mirror_violations(
        os.path.join(ROOT, ".agents", "skills"),
        [os.path.join(ROOT, ".claude", "skills"), os.path.join(ROOT, "skills")])


# to-spec 正典的位置:**相對路徑是單一來源**(票 133 批一 ⑤)。
# 與 `FRICTION_LOG_REL` / `LEGACY_LIST_REL` 同一個理由 —— 要交給
# `git show :<path>` 的相對路徑不得從絕對路徑反算。
# ⚠ 本支與那兩支不同的是:它的路徑原本就**在函式內用字面組出來**,
# 不是 import 時凍結的常數,所以這裡是「把字面抽成常數」,不是解一個反算問題。
TO_SPEC_CANON_REL = ".agents/skills/to-spec/SKILL.md"

MOUNT_MARKERS = (
    "### 3b. Identify the data-integrity sources",
    "**Data Integrity sub-agent prompt**",
    "Clean degradation is mandatory.",
    "Exemption reconciliation (local addition)",
)


def check_to_spec_override(path=None, cwd=None):
    """R5(P2)to-spec 的 inline snippet 覆寫。

    上游允許把 prototype 的 snippet inline 進 spec —— 那與 R1 正面衝突(見 docs/adr/0002)。
    覆寫被 update 蓋掉的話,skill 會開始要求 AI 做 R1 一定會擋的事。
    同樣只判存在與位置(布林),不判內容。

    ## 權威輸入是 **index**,不是工作樹(票 133 批一 ⑤)

    R5 判的是「**要進歷史的那一份**正典」。舊版讀工作樹 ⇒
    `git add <被上游版蓋掉的>` 之後把工作樹改回來,R5 綠、一份缺覆寫的正典進歷史。

    ## 來源綁**執行上下文**,不綁函式

      `path` 給了   -> 讀**那個檔**(工作樹)。**前哨那條鏈**與既有測試走這條。
      `path` 沒給   -> 讀 **index**(`mode_pre_commit` 那條路),`cwd` 供測試指定 repo。

    ⚠ **前哨鏈必須明確傳 `path`** —— 它是**間接**的
    (`mode_hook` → `mount_violations_cached` → `_mount_violations_uncached`),
    留成裸呼叫的話行為會被預設值連帶換掉**而那一行一個字都沒動**;
    而前哨時點沒有 index 這回事(skill 檔可能剛被 `skills-update.sh` 改過還沒 add)。
    守它的是 `test_the_sentry_chain_still_reads_the_worktree`。

    ⚠ **快取不在本票範圍**(裁決):`.cache/mount-check.json` 屬前哨鏈,
    權威層不走它。但它的鍵**只有 skill 目錄的 mtime,沒有「這是哪個來源的結果」**,
    而 `git add` 不改檔案 mtime ⇒ **日後若有人把權威層也接上快取,兩側會共用同一份判定**。

    **必須解包** —— `staged_text` 回的是 tuple,`(None, "…")` 在 `if` 裡是真的(票 13 C)。
    """
    if path is None:
        body, why = staged_text(TO_SPEC_CANON_REL, cwd=cwd)
        if why is not None:
            # **不退回工作樹**(`staged_blob` 的 docstring 逐字要求)。
            # **也不得沿用「找不到正典」那一句** —— 那句話描述的是「檔案不存在」,
            # 而這裡檔案存在、只是不在 index 裡。說錯前提會讓人去找一個
            # 其實還在的檔案(票 13)。
            return ["[R5/fail-closed] %s:%s\n"
                    "     R5 判的是**要進這次 commit 的那一份**正典,所以讀 index "
                    "不讀工作樹。\n"
                    "     它不在 index 裡 ⇒ 「覆寫掛載點還在不在、位置對不對」"
                    "這個問題沒有答案,\n"
                    "     而沒有答案不等於答案是「沒問題」。\n"
                    "     修法:`git add %s`。\n"
                    "     **不退回工作樹** —— 那是另一份東西,退回去就是判錯對象。"
                    % (TO_SPEC_CANON_REL, why, TO_SPEC_CANON_REL)]
    else:
        if not os.path.exists(path):
            return ["[R5] 找不到正典 .agents/skills/to-spec/SKILL.md"]
        body = io.open(path, encoding="utf-8").read()
    if "LOCAL OVERRIDE (prototype snippets)" not in body:
        return ["[R5] 正典 to-spec 缺 inline snippet 覆寫掛載點。\n"
                "     多半是直接跑了 `npx skills update`(會覆蓋本地 patch)。\n"
                "     修復:bash scripts/skills-update.sh(唯一允許的更新入口)"]
    i_impl = body.find("## Implementation Decisions")
    i_ovr = body.find("LOCAL OVERRIDE (prototype snippets)")
    i_test = body.find("## Testing Decisions")
    if not (i_impl != -1 and i_test != -1 and i_impl < i_ovr < i_test):
        return ["[R5] 正典 to-spec 的覆寫位置錯誤:必須落在「## Implementation Decisions」"
                "與「## Testing Decisions」之間(實際 impl=%d, override=%d, test=%d)。\n"
                "     多半是上游改了錨點附近結構,patch 插到錯的地方。"
                % (i_impl, i_ovr, i_test)]
    return []


def check_third_axis_mount(path=None, cwd=None):
    """R5 第三軸掛載點。

    `npx skills update` 會用上游版覆蓋正典 code-review,靜默移除本地第三軸。
    brief 目前留空、不影響行為,但掛載點消失代表 patch 沒被重套 —— 擋下,
    不讓「記得重套」這件事依賴人的記性。

    ## 權威輸入是 **index**,不是工作樹(票 133 批一 ⑥)

    判的是「**要進歷史的那一份**正典」。舊版讀工作樹 ⇒
    `git add <被上游版覆蓋的>` 之後把工作樹改回來,R5 綠、一份少了第三軸的正典進歷史。

    ## 來源綁**執行上下文**,不綁函式

      `path` 給了   -> 讀**那個檔**(工作樹)。**前哨那條鏈**與既有測試走這條。
      `path` 沒給   -> 讀 **index**(`mode_pre_commit` 那條路),`cwd` 供測試指定 repo。

    ⚠ **前哨鏈必須明確傳 `path`**(與 `check_to_spec_override` 同一行,同一個理由)。
    ⚠ **快取不在本票範圍**(裁決)—— 見 `check_to_spec_override` 的 docstring。

    **必須解包** —— `staged_text` 回的是 tuple,`(None, "…")` 在 `if` 裡是真的(票 13 C)。
    """
    if path is None:
        body, why = staged_text(CANON_CODE_REVIEW_REL, cwd=cwd)
        if why is not None:
            # **不退回工作樹**;**也不得沿用「找不到正典」那一句** ——
            # 那句話描述的是「檔案不存在」,而這裡檔案存在、只是不在 index 裡。
            return ["[R5/fail-closed] %s:%s\n"
                    "     R5 判的是**要進這次 commit 的那一份**正典,所以讀 index "
                    "不讀工作樹。\n"
                    "     它不在 index 裡 ⇒ 「第三軸掛載點還在不在、位置對不對」"
                    "這個問題沒有答案,\n"
                    "     而沒有答案不等於答案是「沒問題」。\n"
                    "     修法:`git add %s`。\n"
                    "     **不退回工作樹** —— 那是另一份東西,退回去就是判錯對象。"
                    % (CANON_CODE_REVIEW_REL, why, CANON_CODE_REVIEW_REL)]
    else:
        if not os.path.exists(path):
            return ["[R5] 找不到正典 %s" % os.path.relpath(path, ROOT)]
        body = io.open(path, encoding="utf-8").read()
    missing = [m for m in MOUNT_MARKERS if m not in body]
    if missing:
        return ["[R5] 正典 code-review 缺第三軸掛載點:%s\n"
                "     多半是直接跑了 `npx skills update`(會覆蓋本地 patch)。\n"
                "     修復:bash scripts/skills-update.sh(唯一允許的更新入口)"
                % "、".join('"%s"' % m for m in missing)]

    # 位置判定:錨點插入法真正的失效模式不是「掛載點消失」,
    # 而是上游改動錨點附近結構、patch 插進去但位置錯了 —— 此時字串全在、卻掛錯地方。
    # 只判位置對錯(布林),不判內容好壞(那是審查不是閘門)。
    def at(marker):
        return body.find(marker)

    i_sec3, i_3b, i_sec4 = at("### 3. Identify the standards sources"), \
        at("### 3b. Identify the data-integrity sources"), at("### 4. Spawn")
    i_prompt, i_agg = at("**Data Integrity sub-agent prompt**"), at("### 5. Aggregate")

    misplaced = []
    if not (i_sec3 != -1 and i_sec4 != -1 and i_sec3 < i_3b < i_sec4):
        misplaced.append("3b 節必須落在「### 3.」與「### 4.」之間"
                         "(實際 sec3=%d, 3b=%d, sec4=%d)" % (i_sec3, i_3b, i_sec4))
    if not (i_sec4 != -1 and i_agg != -1 and i_sec4 < i_prompt < i_agg):
        misplaced.append("Data Integrity sub-agent prompt 必須落在「### 4.」與 aggregate 段之間"
                         "(實際 sec4=%d, prompt=%d, agg=%d)" % (i_sec4, i_prompt, i_agg))
    if misplaced:
        return ["[R5] 正典 code-review 第三軸掛載點位置錯誤:\n"
                + "".join("     - %s\n" % m for m in misplaced)
                + "     多半是上游改了錨點附近結構,patch 插到錯的地方。\n"
                  "     檢查 .claude/patches/apply_patches.py 的錨點是否仍成立。"]
    return []


def index_modes(cwd=None):
    """index 裡每條路徑的 mode。**判定依據是 index,不是檔案系統。**

    用 `os.path.isdir()` 判「這是不是 submodule」的話,問題就跑到磁碟上去了 ——
    而磁碟上的樣子隨時會變(目錄被搬走、submodule 沒 init、有人放了同名檔),
    **index 的 mode 才是 git 對「這一格是什麼」的答案**。

    問不到 -> `check_output` 丟例外 -> `mode_pre_commit` 當成「無法取得 staged
    檔案」擋下。fail-closed:問不到不等於「都不是 gitlink」。

    與 `.claude/portable/scanner.py` 的同名函式是**兩份實作**(兩者不共用程式碼:
    本檔隨 `.claude/hooks/` 安裝,scanner 屬 portable 掃描器骨架)。
    同缺陷的兩份實作必然漂開(F-058 家族),所以有一條測試釘住兩者對同一個 repo
    給出相同答案 —— `test_both_staged_listings_agree_on_a_gitlink`。
    """
    out = subprocess.check_output(["git", "ls-files", "--stage", "-z"],
                                  cwd=cwd or ROOT).decode("utf-8", "replace")
    modes = {}
    for rec in out.split("\0"):
        if not rec.strip():
            continue
        meta, _, path = rec.partition("\t")      # `<mode> <sha> <stage>\t<path>`
        fields = meta.split()
        if path and fields:
            modes[path] = fields[0]
    return modes


def gitlink_note(paths):
    """被跳過的 gitlink 進權威層報告。**跳過要看得見,而且要說出由誰守。**

    靜默跳過與「修好」之間差的就是這一段:讀報告的人要分得出
    「判定過、沒事」與「這一格不歸這裡判」。
    """
    return ("[六站閘門] 跳過 %d 格 gitlink(mode 160000),它們不是原始碼:\n"
            % len(paths)
            + "".join("     - %s\n" % p for p in paths)
            + "     那一格記的是一個 commit sha,**由內層 repo 自己的閘門守**。\n")


def staged_paths(cwd=None, gitlinks=None):
    """staged **檔案**清單。**用 -z(NUL 分隔),不是 --name-only + splitlines。**

    git 對非 ASCII 檔名預設回傳 C-quoted 路徑(`"docs/\\345\\217\\260….md"`),
    而下游 `replace("\\\\", "/")`(為正規化 os.path.relpath 的 Windows 反斜線而存在,
    本身正當)會把 escape 的反斜線一起換掉 —— 路徑徹底壞掉,`top` 不再是 docs,
    中文檔名的文件被判成原始碼、被 R2 誤擋。這是 F-042 那個編碼假設的第三次現身。

    不用 `core.quotePath=false`:它只關掉引號,檔名含換行或引號時仍有歧義。
    NUL 是唯一不可能出現在路徑裡的位元組 —— 結構上無歧義,不是剛好夠用。

    **gitlink(mode 160000)不是原始碼,不進判定清單**(票 42)。
    `--name-only` 對 submodule 條目回傳目錄路徑,而 `is_source_path()` 對一個
    沒有副檔名、top 又不在非原始碼清單裡的路徑回 True —— 於是一次純 bump 在
    `grill` / `spec` / `tickets` 被 R2 當成「提交原始碼」擋下(`research` 是
    範圍擋)。實測如此。**`implement` / `review` 放行是巧合,不是判定認得
    gitlink** —— 那兩站只是 R2 在提交時本來就不問的站別。

    而 R2 的擋下訊息**完全不提 gitlink**:使用者會去查站別,查不出所以然 ——
    訊息要說出是哪一個前提沒滿足,不是把人指向錯的方向(票 13)。

    修的範圍**只有「gitlink 不是原始碼」這一句**,`is_source_path` 的其他語意不動。

    `gitlinks`:呼叫端傳入的收集串列(形狀同 `check(..., exemptions=[])`),
    跳過的那幾格會 append 進去,由 `mode_pre_commit` 印進報告。
    **回傳型別不變** —— 不改成 tuple,理由見票 13 C(忘了解包會靜默翻成 fail-open)。

    `--no-renames`(票 148,裁 A):不做 rename 配對 —— 否則 git 把改名配成 `R`,
    而 `R` 不在 `ACM` 裡,改名的目的檔整筆不進逐檔判定(R1/R2/R3/R8 都不評估它)。
    不配對之後,目的檔以 `A` 進清單、按新增檔檢查;來源是 `D`,照舊不進清單(刪除處置不變)。
    """
    out = subprocess.check_output(
        ["git", "diff", "--cached", "-z", "--name-only", "--diff-filter=ACM", "--no-renames"],
        cwd=cwd or ROOT).decode("utf-8", "replace")
    paths = [p for p in out.split("\0") if p.strip()]
    if not paths:
        return []
    modes = index_modes(cwd)
    kept = []
    for p in paths:
        if modes.get(p) == GITLINK_MODE:
            if gitlinks is not None:
                gitlinks.append(p)
            continue
        kept.append(p)
    return kept


# ── 票 146 R10:Claude Code 擴充入口完整性(pre-commit 接線)──────────────────────
#
# 判定只在 redlight.extension_report 裡發生一次;這裡只把結構化結果翻成「硬擋 / 違規 / 放行」。
# **硬擋不受影子豁免**:觀測失敗、authority 缺失、synced 未納管或驗證失敗、policy-only 候選不成立。
# 本規則只證明「已知靜態入口符合 committed policy」,不證明本 session 實際載入集合(runtime 恆 UNPROVEN)。

# 模組層**純字串**常數 —— 不呼叫 `_redlight()`:缺 redlight 時 gate 仍要能載入,
# 才走得到 authority 硬擋那條可讀訊息(五處閉合裁決第 1 點;與 redlight 常數的一致性由 T146-74 鎖)。
EXT_POLICY_PATHS = (".agents/extension-allowlist.json", ".agents/extension-inventory.json")


def _extension_claude_root():
    """claude_root 的唯一注入接縫。production 固定回 None ⇒ redlight 以 `expanduser("~")/.claude` fallback。"""
    return None


def _staged_names_all():
    """`git diff --cached --name-only -z --no-renames` 的**全部**路徑(含刪除),POSIX 分隔,去空。

    `--no-renames`(3h N-1):不做 rename 配對 —— 否則 `git mv x <policy>` 只列目的、藏起來源刪除,
    混合 commit 會被判成 policy-only。"""
    out = subprocess.check_output(["git", "diff", "--cached", "--name-only", "-z", "--no-renames"], cwd=ROOT)
    return [p.replace("\\", "/") for p in out.decode("utf-8", "replace").split("\0") if p.strip()]


def extension_policy_only_commit(names):
    """staged 集合非空,且全部屬兩個 canonical policy 路徑 ⇒ policy-only commit(H-6)。"""
    names = list(names or [])
    return bool(names) and set(names) <= set(EXT_POLICY_PATHS)


def check_extension_integrity(staged_names=None):
    """R10。回傳 `{"hard_block", "violations", "report", "policy_source", "contract_failures"}`(所有分支同一形狀)。

    `contract_failures`(票 175 F-05)是同一次判定記下的契約失敗,只給提交時的阻擋彙總用,不參與判定。

    順序(3g 契約,寫死):0 判定器載入失敗 ⇒ authority 硬擋;1 policy-only ⇒ policy_source="index";
    2 一次 `extension_report`;3 前置觀測失敗 ⇒ (a) 硬擋;4 policy-only ⇒ (e) staged policy 無效 / (f) 對現場
    不成立 ⇒ 硬擋,否則放行(沒有 violations 路徑);5 一般 commit ⇒ (b)(c)(d) 硬擋,否則 VIOLATION 進
    violations(走既有影子規則),DECLARED_OK 放行。
    """
    try:
        names = _staged_names_all() if staged_names is None else list(staged_names)
        policy_only = extension_policy_only_commit(names)
    except Exception:
        policy_only = False
    policy_source = "index" if policy_only else "head"
    lane = u"（policy-only commit，policy_source=index）" if policy_only else u""
    try:
        rl = _redlight()
        if not hasattr(rl, "extension_report"):
            raise ImportError("redlight.extension_report")
    except Exception as e:
        return {"hard_block": u"[R10/fail-closed] 146 判定器不在或無法載入：%s；commit 已擋下%s"
                              % (type(e).__name__, lane),
                "violations": [], "report": None, "policy_source": policy_source, "contract_failures": []}
    contract_failures = []           # 票 175 F-05:同一次判定的契約失敗,只供本次提交的阻擋彙總使用
    try:
        report = rl.extension_report(ROOT, _extension_claude_root(), policy_source=policy_source,
                                     contract_failures=contract_failures)
    except Exception as e:
        return {"hard_block": u"[R10/fail-closed] 146 判定器執行失敗：%s；commit 已擋下%s"
                              % (type(e).__name__, lane),
                "violations": [], "report": None, "policy_source": policy_source, "contract_failures": []}
    res = {"hard_block": None, "violations": [], "report": report, "policy_source": policy_source,
           "contract_failures": contract_failures}
    if report.get("observation") != "ok":
        res["hard_block"] = u"[R10/fail-closed] %s：%s%s" % (report.get("observation"), report.get("reason"), lane)
        return res
    if policy_only:
        facts, inventory = report.get("facts"), report.get("inventory")
        a_state = facts.get("state") if isinstance(facts, dict) else None
        i_state = inventory.get("state") if isinstance(inventory, dict) else None
        if a_state != "ok" or i_state != "ok":
            res["hard_block"] = (u"[R10/fail-closed] policy-only commit（policy_source=index）：staged policy 無效："
                                 u"allowlist=%s/inventory=%s" % (a_state, i_state))
        elif report.get("state") != rl.EXT_DECLARED_OK:
            res["hard_block"] = (u"[R10/fail-closed] policy-only commit（policy_source=index）：staged policy 對現場"
                                 u"不成立：%s" % report.get("reason"))
        return res
    # (a′)(3h N-2):一般 HEAD 路徑的 allowlist facts 非 ok ⇒ 獨立硬擋、不受影子豁免。
    # report 的 state / category 仍依 `_extension_first_reason` 原優先序(VIOLATION / allowlist_state)。
    facts = report.get("facts")
    a_state = facts.get("state") if isinstance(facts, dict) else None
    if a_state != "ok":
        res["hard_block"] = u"[R10/fail-closed] allowlist_state：allowlist %s；本次無法判定" % a_state
        return res
    parts = []
    surfaces = report.get("surfaces") or {}
    errors = surfaces.get("errors") or []
    if errors:
        parts.append(u"%s：觀測失敗：%s: %s（共 %d 筆）"
                     % (rl.EXT_CAT_OBSERVATION, errors[0][0], errors[0][-1], len(errors)))
    synced = report.get("synced")
    if synced is None or synced.get("verified") is not True:
        why = synced.get("reason") if isinstance(synced, dict) else u"synced 未評估"
        parts.append(u"%s：未受管入口：synced（%s）" % (rl.EXT_CAT_UNMANAGED, why))
    if report.get("state") == rl.EXT_UNKNOWN and not parts:
        parts.append(u"%s：%s" % (report.get("category"), report.get("reason")))
    if parts:
        if report.get("state") == rl.EXT_VIOLATION:
            parts.append(u"另有 %s：%s" % (report.get("category"), report.get("reason")))
        res["hard_block"] = u"[R10/fail-closed] " + u"；".join(parts)
        return res
    if report.get("state") == rl.EXT_VIOLATION:
        res["violations"] = [u"[R10] %s" % report.get("reason")]
        return res
    drift = _synced_drift_record(report, rl)
    if drift is not None:
        res["hard_block"] = drift
    return res


# ── 票 175 第一刀:漂移帳(A-1 純時間戳放行的紀錄)────────────────────────────────────
#
# **只在提交時的閘門路徑寫入**(本函式只由 `check_extension_integrity` 呼叫,後者只由 pre-commit 呼叫)。
# 共用判定器 `redlight.extension_report`、status、安裝工具、名冊證據工具一律唯讀、不建立這個檔。
# 紀錄的整檔指紋就是判定時比對一致的那個值:判定器的走訪算一次整檔指紋,契約判定第二次讀檔時
# 以同一份位元組算整檔指紋並要求相等(redlight `_check_skills_manifest`)。**manifest 被讀取兩次,
# 以整檔指紋相等綁定;兩次讀取之間是否曾發生變動,無法由此證明。** 寫入或讀取失敗 ⇒ 擋。
SYNCED_DRIFT_LEDGER = os.path.join(ROOT, ".dev", "synced-drift.jsonl")
SYNCED_DRIFT_COMPARISON = u"正規化後結構相等"
SYNCED_DRIFT_REVIEW = u"未審閱"
SYNCED_DRIFT_KIND = "synced-drift"
SYNCED_DRIFT_TIER = "A-1"
_GIT_BLOB_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.ASCII)


# ── 票 175 第一刀(丁):R10 阻擋紀錄(規格 B)───────────────────────────────────────────
#
# 提交時 R10 判定為擋 ⇒ 以既有的 `log_intercept` 在攔截帳本追加**恰好一筆**彙總紀錄。
# 欄位只由判定器既有結果(名冊 + 同一次走訪)對應而來;不記原始內容、指紋全文、路徑、判定器的自由文字。
# **紀錄不改變判定**:整理或寫入任何錯誤 ⇒ 判定與結束碼不變,只印「阻擋紀錄未寫入」。
# 只在提交時的閘門路徑呼叫(`mode_pre_commit`);status、安裝工具、名冊證據工具不經過這裡。
# 契約檔的失敗依同一次判定記下的邏輯路徑與代碼分類(F-05),不拆解顯示文字;邏輯路徑只用來分類,不寫進帳本。
R10_BLOCK_MESSAGE = u"[R10] 阻擋彙總（提交時）"
R10_EXT_CLASSES = ("md", "txt", "py", "js", "mjs", "html", "xsd", "json")
_R10_TEXT_EXT = ("md", "txt")
_R10_PROGRAM_EXT = ("py", "js", "mjs", "html")
_R10_SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}", re.ASCII)
_R10_MAX_NAMES = 20
_R10_LOGGED = set()


def _r10_ext_class(path):
    leaf = path.rsplit("/", 1)[-1]
    if "." not in leaf:
        return "other"
    ext = leaf.rsplit(".", 1)[-1].lower()
    return ext if ext in R10_EXT_CLASSES else "other"


# manifest 走到正規化才會產生的失敗類別(redlight `normalize_skills_manifest` 的代碼類別)。
_R10_NORMALIZATION_CATEGORIES = frozenset(("contract_encoding", "contract_json", "contract_duplicate_key",
                                           "contract_type", "contract_keys", "contract_format"))


def _r10_contract_category(failure, skm, pin_key):
    """一筆契約失敗 ⇒ 彙總類別。只看它自己的邏輯路徑與代碼;雙讀不一致維持歸在「正規化失敗」。"""
    if failure["path"] != skm:
        return "contract_mismatch"
    if (failure["category"], failure["field"]) == ("contract_pin", pin_key):
        return "manifest_normalized_mismatch"
    if failure["category"] in _R10_NORMALIZATION_CATEGORIES or failure["field"] == "manifest_changed":
        return "manifest_normalization_failed"
    return "contract_mismatch"


def _r10_block_summary(ext, rl):
    """`check_extension_integrity` 的結果 ⇒ 阻擋紀錄的結構化欄位(規格 B2)。只讀,不拋例外以外的副作用。"""
    report = ext.get("report") if isinstance(ext.get("report"), dict) else {}
    cats = {}

    def bump(key, n=1):
        if n > 0:
            cats[key] = cats.get(key, 0) + n
    inv = report.get("inventory") if isinstance(report.get("inventory"), dict) else None
    policy = inv.get("policy") if inv is not None and inv.get("state") == "ok" else None
    version = policy.get("version") if isinstance(policy, dict) else None
    known = (rl.EXT_INVENTORY_VERSION, rl.EXT_INVENTORY_VERSION_CONTRACT,
             getattr(rl, "EXT_INVENTORY_VERSION_MANIFEST", None))
    if type(version) is not int or version not in known:
        version = "unknown"
    synced = report.get("synced") if isinstance(report.get("synced"), dict) else None
    synced_failed = synced is not None and synced.get("verified") is not True
    inventory_invalid = inv is not None and inv.get("state") != "ok"
    files = []
    registered = set()
    if inventory_invalid:
        bump("inventory_invalid")
    elif synced_failed and isinstance(policy, dict):
        want = dict((e["path"], e) for e in policy.get("entries") or [])
        surfaces = report.get("surfaces") if isinstance(report.get("surfaces"), dict) else {}
        have = dict((p, s) for p, s in (surfaces.get("synced_files") or []))
        registered = set(p.split("/")[2] for p in want if p.startswith("skills/%s/" % rl.EXT_BUCKET_TOKEN)
                         and len(p.split("/")) >= 4)
        sha_mismatch = 0
        for p in sorted(set(want) | set(have)):
            parts = p.split("/")
            skill = parts[2] if p.startswith("skills/") and len(parts) >= 4 else None
            if p not in want:
                files.append(p)
                bump("unknown_skill" if skill is not None and skill not in registered else "added_file")
            elif p not in have:
                files.append(p)
                bump("missing_file")
            elif "contract" in want[p]:
                continue
            elif have[p] is None or have[p] != want[p].get("sha256"):
                files.append(p)
                sha_mismatch += 1
                cls = _r10_ext_class(p)
                bump("text_mismatch" if cls in _R10_TEXT_EXT else
                     "program_mismatch" if cls in _R10_PROGRAM_EXT else "other_file_mismatch")
        # 票 175 F-05:依同一次判定記下的(邏輯路徑、類別、欄位代碼)分類。筆數對不上 ⇒ 不編造分類,視為紀錄失敗。
        failures = list(ext.get("contract_failures") or [])
        if len(failures) != max(0, int(synced.get("mismatch") or 0) - sha_mismatch):
            raise ValueError("contract failures incomplete")
        skm = rl.EXT_CONTRACT_PATHS.get(getattr(rl, "EXT_CONTRACT_SKM", None))
        for failure in failures:
            files.append(failure["path"])
            bump(_r10_contract_category(failure, skm, getattr(rl, "SKM_PIN_KEY", None)))
    if report.get("state") == rl.EXT_VIOLATION or (not synced_failed and not inventory_invalid):
        bump("other")
    names, unlisted = set(), 0
    for p in files:
        parts = p.split("/")
        name = parts[2] if p.startswith("skills/") and len(parts) >= 4 else None
        if name is not None and name in registered and _R10_SKILL_NAME.fullmatch(name):
            names.add(name)
        else:
            unlisted += 1
    exts = {}
    for p in files:
        cls = _r10_ext_class(p)
        exts[cls] = exts.get(cls, 0) + 1
    ordered = sorted(names)
    return {"inventory_version": version, "categories": cats, "files_total": len(files),
            "skill_names": ordered[:_R10_MAX_NAMES], "skill_names_total": len(ordered),
            "unlisted": unlisted, "extensions": exts}


R10_LEDGER_NOT_IGNORED_NOTE = u"[閘門/帳本] 阻擋紀錄未寫入（帳本未被忽略或無法確認）—— 判定與結束碼不受影響。\n"
R10_CHECK_IGNORE_TIMEOUT = 10


def _git_check_ignore(root, rel):
    """`git check-ignore -q -- <rel>`(不帶 --no-index:已受追蹤的檔不算被忽略)。抽成函式是為了讓失敗可以被測試注入。"""
    return subprocess.run(["git", "--no-optional-locks", "check-ignore", "-q", "--", rel], cwd=root,
                          capture_output=True, timeout=R10_CHECK_IGNORE_TIMEOUT)


def _r10_ledger_ignored(path):
    """票 175 修正 A:實際要寫入的那個 repo(ROOT)中,這個完整預定路徑是否被忽略。

    只有退出碼 0(被忽略)算數;1(未被忽略,含已受追蹤)、其他退出碼、逾時、無法執行、路徑不在 repo 內 ⇒ False。
    只查詢,不建立任何檔案或資料夾。
    """
    try:
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if rel == ".." or rel.startswith("../") or os.path.isabs(rel):
            return False
        return _git_check_ignore(ROOT, rel).returncode == 0
    except Exception:
        return False


def _r10_log_block(ext):
    """R10 在提交時判定為擋 ⇒ 攔截帳本恰好一筆。同一個 `ext` 只寫一次(防重複);任何錯誤都不改判定。

    票 175 修正 A:**當月帳本的完整預定路徑在該 repo 受到忽略**才寫;否則(未被忽略、已受追蹤、查詢失敗、逾時)
    一律不寫、不建立帳本檔或其上層資料夾,只印註明。下游 `.dev/` 未被忽略時,被擋的提交不會留下未追蹤檔。
    """
    key = id(ext)
    if key in _R10_LOGGED:
        return
    _R10_LOGGED.add(key)
    try:
        now = datetime.datetime.now(datetime.timezone.utc)
        if not _r10_ledger_ignored(intercept_path(now.strftime("%Y-%m"))):
            _err(R10_LEDGER_NOT_IGNORED_NOTE)
            return
        fields = _r10_block_summary(ext, _redlight())
        status = []
        log_intercept(R10_BLOCK_MESSAGE, at_commit=True, now=now, fields=fields, status=status)
    except Exception as e:
        _err(u"[閘門/帳本] 阻擋紀錄未寫入(%s)—— 判定與結束碼不受影響。\n" % type(e).__name__)


def _git_ls_files(root, rel):
    """`git ls-files -- <rel>`:有輸出 ⇒ 已受追蹤。抽成函式是為了讓失敗可以被測試注入。"""
    return subprocess.run(["git", "--no-optional-locks", "ls-files", "--", rel], cwd=root,
                          capture_output=True, timeout=R10_CHECK_IGNORE_TIMEOUT)


def _drift_ledger_unprotected():
    """漂移帳的完整路徑在本 repo 是否**未受追蹤且受到忽略**。符合 ⇒ None;否則 `(代碼, 原因)`。

    只查詢,不讀帳本、不建立任何檔案或資料夾。逾時、無法執行、非預期的結束碼 ⇒ 無法確認(呼叫端擋)。
    """
    unverifiable = ("ledger_unverifiable", u"無法確認是否未受 Git 追蹤且受到忽略。"
                                           u"請先排除 git 查詢失敗或逾時的原因，再重試")
    try:
        lane = os.path.relpath(SYNCED_DRIFT_LEDGER, ROOT).replace("\\", "/")
        listed = _git_ls_files(ROOT, lane)
        if listed.returncode != 0:
            return unverifiable
        if listed.stdout.strip():
            return "ledger_tracked", (u"已受 Git 追蹤。請保留本機的帳本檔案；由使用者確認後自行處理它的 Git 追蹤狀態，"
                                      u"之後再確認這個路徑受到忽略。只加入忽略樣式不能解決")
        ignored = _git_check_ignore(ROOT, lane).returncode
    except Exception:
        return unverifiable
    if ignored == 0:
        return None
    if ignored == 1:
        return "ledger_not_ignored", (u"未被忽略。請在 .gitignore 加入 /.dev/synced-drift.jsonl，"
                                      u"並檢查是否有否定樣式（以 ! 開頭）蓋過它")
    return unverifiable


def _drift_ledger_read_bytes(path):
    """漂移帳整檔位元組。抽成函式是為了讓「讀取失敗」可以被測試注入。"""
    with io.open(path, "rb") as fh:
        return fh.read()


def _drift_ledger_last(raw, rl, target):
    """驗證**整份**漂移帳的位元組 ⇒ 最後一筆紀錄(空檔 ⇒ None);任何一行不符 ⇒ ValueError。不讀檔、不改檔。

    相容基準是 `_synced_drift_record` 實際寫出的紀錄。非空檔必須以 LF 或 CRLF 結尾;每一實體行都是 UTF-8 的
    JSON 物件,沒有空白行、重複鍵、非標準數值,必要欄位齊全且型別正確。未知的額外欄位不視為損壞;
    歷史紀錄的指紋與基準不必等於現行值。沒有任何欄位合法為 null:名冊狀態 ok 時 blob 必有值,版本是常數。
    """
    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("duplicate key")
        return out

    def reject(_name):
        raise ValueError("non-standard number")

    def text(value):
        return isinstance(value, str) and bool(value)
    fixed = {"kind": SYNCED_DRIFT_KIND, "rule": "R10", "tier": SYNCED_DRIFT_TIER, "path": target,
             "comparison": SYNCED_DRIFT_COMPARISON, "review": SYNCED_DRIFT_REVIEW}
    if not raw:
        return None
    rows = raw.split(b"\n")
    if rows.pop() != b"":
        raise ValueError("no final newline")
    last = None
    for row in rows:
        last = json.loads(row.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject)
        if not isinstance(last, dict):
            raise ValueError("not an object")
        baseline = last.get("baseline")
        blob = baseline.get("inventory_blob") if isinstance(baseline, dict) else None
        if not (all(last.get(key) == value for key, value in fixed.items())
                and text(last.get("ts")) and text(last.get("read_note"))
                and rl._is_sha256_hex(last.get("sha256")) and rl._is_sha256_hex(last.get(rl.SKM_PIN_KEY))
                and type(last.get("normalization_version")) is int
                and isinstance(baseline, dict) and baseline.get("contract") == rl.EXT_CONTRACT_SKM
                and rl._is_sha256_hex(baseline.get(rl.SKM_PIN_KEY))
                and isinstance(blob, str) and _GIT_BLOB_ID.fullmatch(blob)):
            raise ValueError("field missing or malformed")
    return last


def _synced_drift_record(report, rl, now=None):
    """名冊 version 6 且本次放行 ⇒ 追加(或去重略過)一筆漂移紀錄;回傳 None 或硬擋訊息。

    「哪一筆靠正規化放行」由名冊(HEAD 的 v6 基準那一筆)與同一次 `extension_report` 的走訪資料推得,
    不新增 synced 報告的鍵。去重:最後一筆的同一目標、同一基準、整檔指紋相同 ⇒ 不追加。
    漂移帳已存在但讀不到 ⇒ `read_failed`;任何一行損壞 ⇒ `corrupt`;兩者都不修復、不覆寫、不略過。
    路徑存在但不是一般檔(目錄、連結等)⇒ 不寫、`write_failed`。
    """
    inv = report.get("inventory")
    policy = inv.get("policy") if isinstance(inv, dict) and inv.get("state") == "ok" else None
    v6 = getattr(rl, "EXT_INVENTORY_VERSION_MANIFEST", None)
    if not isinstance(policy, dict) or v6 is None or policy.get("version") != v6:
        return None
    target = rl.EXT_CONTRACT_PATHS[rl.EXT_CONTRACT_SKM]
    lane = rel(SYNCED_DRIFT_LEDGER)

    def block(code, what):
        return u"[R10/fail-closed] drift_ledger/%s：漂移帳（%s）%s；commit 已擋下" % (code, lane, what)
    base = [e for e in policy.get("entries") or [] if isinstance(e, dict) and e.get("path") == target
            and isinstance(e.get("contract"), dict)]
    if len(base) != 1:
        return block("baseline_missing", u"找不到 version 6 的 manifest 基準")
    pin = (base[0]["contract"].get("pins") or {}).get(rl.SKM_PIN_KEY)
    surfaces = report.get("surfaces") if isinstance(report.get("surfaces"), dict) else {}
    whole = dict((p, s) for p, s in (surfaces.get("synced_files") or [])).get(target)
    if not rl._is_sha256_hex(whole) or not rl._is_sha256_hex(pin):
        return block("manifest_sha_missing", u"取不到判定時比對一致的整檔指紋")
    baseline = {"contract": rl.EXT_CONTRACT_SKM, rl.SKM_PIN_KEY: pin, "inventory_blob": inv.get("blob")}
    # 帳本未受保護 ⇒ 一律擋。必須在讀帳本之前:去重後不需要寫入,也不得略過這項確認。
    unprotected = _drift_ledger_unprotected()
    if unprotected is not None:
        return block(unprotected[0], u"%s（帳本路徑：/%s）"
                     % (unprotected[1], lane))
    last = None
    try:
        st = os.lstat(SYNCED_DRIFT_LEDGER)
    except FileNotFoundError:
        st = None
    except OSError:
        return block("read_failed", u"無法取得狀態")
    if st is not None:
        if not stat.S_ISREG(st.st_mode):
            return block("write_failed", u"不是一般檔，未寫入")
        try:
            raw = _drift_ledger_read_bytes(SYNCED_DRIFT_LEDGER)
        except Exception:
            return block("read_failed", u"無法讀取")
        try:
            last = _drift_ledger_last(raw, rl, target)
        except Exception:
            return block("corrupt", u"格式損壞（整份驗證未通過）")
    if last is not None and last.get("path") == target and last.get("baseline") == baseline \
            and last.get("sha256") == whole:
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rec = {"ts": now.isoformat(), "kind": SYNCED_DRIFT_KIND, "rule": "R10", "tier": SYNCED_DRIFT_TIER, "path": target,
           "comparison": SYNCED_DRIFT_COMPARISON, "review": SYNCED_DRIFT_REVIEW,
           "sha256": whole, rl.SKM_PIN_KEY: pin,
           "normalization_version": getattr(rl, "SKM_NORMALIZATION_VERSION", None), "baseline": baseline,
           "read_note": u"manifest 讀取兩次，以整檔指紋相等綁定；兩次讀取之間是否曾變動無法由此證明"}
    try:
        _append_jsonl(SYNCED_DRIFT_LEDGER, rec)
    except Exception:
        return block("write_failed", u"無法寫入")
    return None


def incomplete_check_note(incomplete):
    """提交輸出最後那一段:本次 staged 裡**未完整檢查**的檔案(票 152 D7)。

    `incomplete` 是 `[(路徑, [trace 標籤…])]`。空 ⇒ 回空字串(什麼都不印)。
    **只提示,不改變擋或放的結果** —— 呼叫端在決定 rc 之後才印它。
    要它存在的理由:「放行但沒檢查完」與「檢查完而放行」在 rc 上長得一樣,
    不印出來的話,前者就是一個靜默的缺口(P1 / P2 的「可見」就是指這一段)。
    """
    if not incomplete:
        return ""
    lines = [u"\n[六站閘門/pre-commit] 以下檔案未完整檢查(只提示,不影響本次結果):\n"]
    for path, marks in incomplete:
        lines.append(u"  %s —— %s\n" % (path, u"、".join(marks)))
    return u"".join(lines)


def mode_pre_commit():
    """權威判定:掃 staged 檔案 + R4 副本一致性 + R5 第三軸掛載點。"""
    # **票 89:放在最前面,而且刻意不進 `violations`。**
    # 走一般那條路的話,影子開著時會被寫進 shadow-log 並回 0 ——
    # 而本條要偵測的**正是影子開著這件事**,於是它永遠不可能觸發。
    # 一條只在它不需要的時候才生效的檢查比沒有檢查更糟:它會被當成有守。
    up_v, up_note = upstream_shadow_violation()
    if up_note:
        _err(up_note)
    if up_v:
        _err("\n[六站閘門/pre-commit] commit 已擋下:\n\n  %s\n" % up_v)
        return 1
    gitlinks = []
    try:
        staged = staged_paths(gitlinks=gitlinks)
    except Exception as e:
        _err("[六站閘門] 無法取得 staged 檔案:%s\n" % e)
        return 1
    if gitlinks:
        _err(gitlink_note(gitlinks))
    # 票 146 R10:在逐檔 check、影子分支與 R4 之前。硬擋不進 `violations` —— 那條路會被影子放行。
    try:
        staged_all = _staged_names_all()
    except Exception as e:
        # 票 175 F-04:沒有判定結果可彙總(report 為 None)⇒ 固定內容:版本 unknown、other 計 1、其餘為 0 或空。
        # files_total 為 0 的意思是「可辨識的受影響檔案為零」,實際數量未知。不讀名冊,不重新取得 staged 清單。
        _r10_log_block({"hard_block": "staged_unavailable", "violations": [], "report": None,
                        "policy_source": None, "contract_failures": []})
        _err("[六站閘門] 無法取得 staged 檔案(含刪除)—— [R10/fail-closed] 判定不了 commit 的範圍:%s\n" % e)
        return 1
    ext = check_extension_integrity(staged_all)
    if ext["hard_block"]:
        _r10_log_block(ext)           # 票 175 丁:R10 硬擋出口(與下面的違規出口共用同一個防重複寫入點)
        _err("\n[六站閘門/pre-commit] commit 已擋下:\n\n  %s\n" % ext["hard_block"])
        return 1
    if ext["policy_source"] == "index":
        _err(u"[R10/policy-only] policy-only commit（policy_source=index）：staged 候選 policy 對現場成立"
             u"（DECLARED_OK；runtime 仍 UNPROVEN）。這是候選驗證，不是 HEAD 已生效的 policy。\n")
    violations = list(ext["violations"])
    # 刪規則輪:降級位置的結果收在這裡 —— 印出、不擋、不進影子日誌(裁決 b)。
    advisories = []
    incomplete = []      # 票 152 D7:未完整檢查的檔案 —— 只提示,不改變擋或放
    for f in staged:
        used = []
        seen = []
        m = check(f, None, at_commit=True, trace=seen, exemptions=used)
        marks = [t for t in seen if t in (TRACE_R8_UNCHECKED, TRACE_R3_UNPAIRED)]
        if marks:
            incomplete.append((f.replace("\\", "/"), marks))
        # 提交時 content 未知(檔案已經寫進去了),所以 changes_bytes 記 None ——
        # 「不知道有沒有變」不得寫成「確定沒變」。
        if m and _check_is_advisory():
            # `check()` 的出口(提交逐檔):只住降級組 ⇒ 提示;判定訊息記進豁免帳本(裁決 a)。
            log_exemptions(used, verdict=None, at_commit=True, content=None,
                           tool="pre-commit", advisory=m)
            advisories.append(m)
            continue
        log_exemptions(used, verdict=m, at_commit=True, content=None,
                       tool="pre-commit")
        if m:
            violations.append(m)
    violations += check_skill_copies()      # R4:保留硬擋,不在降級位置
    # R5 兩支、R6、R9:降級位置。**依呼叫位置分流,不看訊息文字** ——
    # 名單裡沒有該代號時,同一個位置照舊擋(恢復只要拿掉名單裡那一格)。
    for code, positioned in (("R5", check_third_axis_mount), ("R5", check_to_spec_override),
                             ("R6", check_legacy_list), ("R9", check_friction_numbers)):
        (advisories if code in ADVISORY_RULES else violations).extend(positioned())
    if advisories:
        _err(_advisory_text(advisories))
    if violations:
        if shadow_active():
            # 影子:不擋,逐筆寫進 shadow-log(每筆一個規則,per-rule 晉升要逐條算)。
            for v in violations:
                log_shadow(v, at_commit=True)
            _err("[六站閘門/影子] %d 項本該擋下,已寫進 %s(影子模式:不擋)。\n"
                 % (len(violations), rel(SHADOW_LOG)))
            _err(incomplete_check_note(incomplete))
            return 0
        if ext["violations"]:
            _r10_log_block(ext)       # 票 175 丁:R10 一般違規出口(影子模式在上面已 return,不寫)
        _err("\n[六站閘門/pre-commit] commit 已擋下,%d 項違規:\n\n" % len(violations))
        for v in violations:
            _err("  %s\n" % tag_enforce(v))
        # **不寫繞過方式**(票 13 B)。原本這裡是
        # 「如確定要略過:git commit --no-verify(會留下紀錄,請自行負責)」,
        # 兩個問題:
        #
        #   一、**enforcement 訊息不得提示自身的繞過方式。** 訊息要說出哪一個前提
        #       沒滿足(讓人去修),不是提供一條不必滿足前提的出口(讓人去繞)。
        #       前者把人推向修好,後者推向略過 —— 而被煩到的規則會被關掉,
        #       提示語等於幫它加速。
        #
        #   二、**「會留下紀錄」是假陳述。** `--no-verify` 在 git 裡不留任何痕跡:
        #       commit 上沒有標記、reflog 也不記。宣稱一個不存在的機制比不寫更糟 ——
        #       它讓人以為有事後對帳,於是更放心用。
        #
        # 真的需要逃生門的話,它要有**真的會留痕**的機制,而不是一句宣稱。
        _err("\n上面每一項都指出了是哪一個前提沒滿足 —— 修掉它們再提交。\n")
        _err(incomplete_check_note(incomplete))
        return 1
    _err(incomplete_check_note(incomplete))
    return 0


def gate_runtime_problem(root, prefix, base_prefix, version_info):
    """票 156:gate 自己的便宜身分檢查 —— 只做第三節第 4 條的前兩項。

    在 `<root>/.venv-gates` 這個 venv 裡、Python 3.11.x。回 None = 合法;回字串 = 擋下訊息。
    完整套件比對只在 verify_gates / runtime_identity —— 這裡每一次 hook 都跑,所以只做便宜的。
    路徑判法與 `runtime_identity.evaluate` 前兩項相同(realpath + normcase)。
    **只由 `__main__` 呼叫**(D-S4-1):`import gate` 本身不得觸發。
    """
    venv = os.path.join(str(root), ".venv-gates")

    def same(a, b):
        return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))

    reasons = []
    if prefix is None or base_prefix is None or same(prefix, base_prefix):
        reasons.append("不在 venv 裡(sys.prefix == sys.base_prefix:%s)" % prefix)
    elif not same(prefix, venv):
        reasons.append("sys.prefix 不是本 repo 的 .venv-gates:實得 %s" % prefix)
    vi = tuple(version_info or ())
    if vi[:2] != (3, 11):
        reasons.append("Python 必須是 3.11.x,實得 %s" % (".".join(str(x) for x in vi) or "?"))
    if not reasons:
        return None
    return ("[六站閘門/gate_runtime_problem] 閘門只在 %s 的直譯器裡執行 —— %s。\n"
            "     請經 sh .claude/bin/gatepy 啟動;.venv-gates 不存在就從上游 checkout 執行 "
            "setup_gates_env.py <repo> 建立(票 156)。本檢查不退回其他直譯器。\n"
            % (venv, ";".join(reasons)))


if __name__ == "__main__":
    _runtime = gate_runtime_problem(ROOT, sys.prefix, sys.base_prefix, sys.version_info)
    if _runtime:
        _err(_runtime)
        sys.exit(2)
    sys.exit(mode_pre_commit() if "--pre-commit" in sys.argv else mode_hook())
