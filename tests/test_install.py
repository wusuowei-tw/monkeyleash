# -*- coding: utf-8 -*-
"""安裝器 —— 預設值(F-062)與產出的標記表。

**為什麼這個檔案叫 `test_install.py`**:R3 由實作反查測試,規則問的是
`tests/test_<實作名>.py`。既有的測試叫 `test_install_defaults.py` ——
對人來說看得出是它的測試,**對規則來說 `install.py` 沒有測試**,
於是 R3 的前半永遠擋著它,而擋下的訊息說「請先寫測試」,
現場卻是測試早就寫好了。人看名字的意思,規則看名字的形狀。

`test_install_defaults.py` 的內容已併進本檔(`git mv` + 合併)。
先前判斷「R7 沒有刪除出口所以併不了」是錯的 —— 見 F-076:
被擋的是我加了 `cd` 前綴的指令形狀,不是 `git mv` 本身。
"""
import importlib.util
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PORTABLE = os.path.join(HERE, "..", ".claude", "portable")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(PORTABLE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def install_mod():
    return _load("install_under_test", "install.py")


@pytest.fixture(scope="module")
def manifest_mod():
    return _load("manifest_for_install_test", "manifest.py")


class TestInstallerDefaults:
    """安裝器預設值(F-062):洩漏 hook 接線 + .gitignore 秘密檔。

    負控實測(2026-08-11,真安裝出的 repo):HOOK 只接 gate.py 時,
    含真 API key 的 commit 直接成功 —— F-055(洩漏 hook 不隨 clone 走)
    的安裝端後果。這裡把兩個預設值釘成紅燈過的規格。
    """

    def test_hook_wires_leak_scan_before_gate(self, install_mod):
        """pre-commit 樣板必須先跑 leak_scan 再跑 gate —— 秘密進歷史前的唯一便宜時點。
        只比指令行,不比原始字串 index:註解裡提到腳本名不算接線。"""
        cmds = [l for l in install_mod.HOOK.splitlines()
                if l.strip() and not l.lstrip().startswith("#")]
        leak = [i for i, l in enumerate(cmds) if "leak_scan.py" in l]
        gate = [i for i, l in enumerate(cmds)
                if "gate.py" in l and "--pre-commit" in l]
        assert leak, "HOOK 沒有執行 leak_scan 的指令行:裝出的 repo 對洩漏 commit 全放行"
        assert gate, "HOOK 沒有執行 gate.py --pre-commit 的指令行"
        assert leak[0] < gate[0], "洩漏偵測要在權威判定之前"

    def test_hook_fails_closed_on_leak(self, install_mod):
        """leak_scan 非零退出必須終止 commit,不能只是印一句就往下走。"""
        line = next(l for l in install_mod.HOOK.splitlines() if "leak_scan.py" in l)
        assert "|| exit 1" in line

    def test_gitignore_secrets_cover_common_shapes(self, install_mod):
        """新 repo 的第一個秘密通常叫 .env —— 預設值必須守到它與常見變體。
        副檔名組裝而不寫死:寫死會被 leak_scan 擋住本檔的 commit。"""
        secrets = set(install_mod.GITIGNORE_SECRETS)
        must_have = ((".env", ".env.*", "credentials.json",
                      "service-account*.json")
                     + tuple("*." + ext for ext in ("pem", "pfx", "p12", "key")))
        for must in must_have:
            assert must in secrets, "秘密檔預設清單漏了 %s" % must
        assert "!.env.example" in secrets, ".env.example 是文件不是秘密,要留出口"

    def test_framework_ignores_unchanged(self, install_mod):
        """框架垃圾清單不因秘密清單的加入而變動(前導斜線語意見 install.py 註解)。"""
        assert install_mod.GITIGNORE_FRAMEWORK == (
            "__pycache__/", ".cache/", "/.claude/skills/", "/skills/",
            ".venv-gates/",  # 票 156 G4:framework 清單含 .venv-gates/
            "/.dev/synced-drift.jsonl")  # 票 175:漂移帳(精確一行,不忽略整個 .dev/)


class TestEnumerationDoesNotLoseFilesToGitignore:
    """`--exclude-standard` 把 **ignored** 排除在外 —— 補了 untracked,少了這半。

    `source_files()` 的 docstring **描述了同一個病**:
    「只取 `git ls-files` 的話,還沒 commit 的框架檔會靜默漏帶:
    安裝照樣成功、閘門照樣擋、輸出全綠。」它修好了 untracked 那半就停了。

    量化實測:`.claude/` 被 gitignore → 框架檔完全不進列舉 →
    裝出**沒有閘門的 repo** → `verify_gates` 崩潰。而安裝本身是成功的、安靜的。
    """

    def test_ignored_framework_files_are_enumerated(self, install_mod, tmp_path,
                                                    monkeypatch):
        import subprocess
        root = tmp_path / "src"
        (root / ".claude" / "hooks").mkdir(parents=True)
        for c in ("init -q", "config user.email t@t", "config user.name t"):
            subprocess.run(["git"] + c.split(), cwd=str(root), capture_output=True)
        open(str(root / ".claude" / "hooks" / "gate.py"), "w").write("x = 1\n")
        open(str(root / ".gitignore"), "w").write(".claude/\n")
        subprocess.run(["git", "add", "-A"], cwd=str(root), capture_output=True)
        subprocess.run(["git", "commit", "-qm", "b"], cwd=str(root),
                       capture_output=True)
        monkeypatch.setattr(install_mod, "SRC_ROOT", str(root))

        all_files, _ = install_mod.source_files()
        assert ".claude/hooks/gate.py" in all_files, (
            "被 gitignore 蓋住的框架檔沒有進列舉 —— 會裝出沒有閘門的 repo:%s"
            % all_files)

    def test_it_says_so_when_framework_files_were_hidden(self, install_mod,
                                                        tmp_path, monkeypatch):
        """**被 gitignore 蓋住的框架檔本身是個怪狀態,所以不只帶,還要出聲。**

        少了這句,下一個人不會知道他的 .gitignore 正在對抗安裝器。
        """
        import subprocess
        root = tmp_path / "src2"
        (root / ".claude" / "hooks").mkdir(parents=True)
        for c in ("init -q", "config user.email t@t", "config user.name t"):
            subprocess.run(["git"] + c.split(), cwd=str(root), capture_output=True)
        open(str(root / ".claude" / "hooks" / "gate.py"), "w").write("x = 1\n")
        open(str(root / ".gitignore"), "w").write(".claude/\n")
        subprocess.run(["git", "add", "-A"], cwd=str(root), capture_output=True)
        subprocess.run(["git", "commit", "-qm", "b"], cwd=str(root),
                       capture_output=True)
        monkeypatch.setattr(install_mod, "SRC_ROOT", str(root))
        assert hasattr(install_mod, "ignored_framework_files")
        assert ".claude/hooks/gate.py" in install_mod.ignored_framework_files()

    def test_mirrors_and_bytecode_are_not_dragged_in(self, install_mod, tmp_path,
                                                     monkeypatch):
        """**負控**:不是「所有 ignored 都帶」。

        鏡像(`.claude/skills/`)不在任何框架前綴底下,`in_scope` 為假;
        本例的 `.claude/hooks/__pycache__/` 剛好在標記表標 `skip`,但那只是其中兩個目錄的事實,
        不是通則 —— 位元碼的全域排除在 install.py 的 `is_bytecode`(票 172)。
        少了這條,「一律帶」也會讓上面兩條過 —— 而那會把鏡像與位元碼裝進新 repo。
        """
        import subprocess
        root = tmp_path / "src3"
        (root / ".claude" / "skills" / "tdd").mkdir(parents=True)
        (root / ".claude" / "hooks" / "__pycache__").mkdir(parents=True)
        for c in ("init -q", "config user.email t@t", "config user.name t"):
            subprocess.run(["git"] + c.split(), cwd=str(root), capture_output=True)
        open(str(root / ".claude" / "skills" / "tdd" / "SKILL.md"), "w").write("x\n")
        open(str(root / ".claude" / "hooks" / "__pycache__" / "g.pyc"), "w").write("x")
        open(str(root / ".gitignore"), "w").write(".claude/\n")
        subprocess.run(["git", "add", "-A"], cwd=str(root), capture_output=True)
        subprocess.run(["git", "commit", "-qm", "b"], cwd=str(root),
                       capture_output=True)
        monkeypatch.setattr(install_mod, "SRC_ROOT", str(root))
        hidden = install_mod.ignored_framework_files()
        assert not [p for p in hidden if "/skills/" in p], hidden
        assert not [p for p in hidden if "__pycache__" in p], hidden


class TestTheInstallerProducesAManifest:
    """標記表自己標 `ask`,所以**不會被 copy 桶帶過去** —— 安裝器必須產它。

    沒有的話,裝出來的 repo 一張標記表都沒有:`_table()` 回空 ->
    每個檔案都退化成預設 `copy`、`in_scope` 跟著失真。
    而那個狀態是**靜默**的:安裝成功、hook 裝好、大部分測試照樣綠,
    只有兩條會紅,而且紅得像是那兩條測試自己的問題。

    實測(淨室安裝 2026-08-13):`.agents/` 底下只有 legacy 清單、站別定義、
    skills —— 沒有 portable-manifest.txt。
    """

    def test_the_installer_can_generate_one(self, install_mod, tmp_path):
        assert hasattr(install_mod, "generate_manifest"), \
            "安裝器不會產標記表 —— 而它標 ask,不會被 copy 桶帶過去"
        install_mod.generate_manifest(str(tmp_path))
        assert (tmp_path / ".agents" / "portable-manifest.txt").exists()

    def test_the_generated_table_marks_itself_ask(self, install_mod, manifest_mod,
                                                  tmp_path):
        """db7205b 的語意要跟著裝過去,否則新 repo 的更新路徑會 blind-copy 它。"""
        install_mod.generate_manifest(str(tmp_path))
        table = manifest_mod.load_table(
            str(tmp_path / ".agents" / "portable-manifest.txt"))
        assert manifest_mod.mark_in(".agents/portable-manifest.txt", table) == "ask"

    def test_the_generated_table_covers_the_framework_tests(
            self, install_mod, manifest_mod, tmp_path):
        """新加的框架測試也要在表裡 —— 漏一個框架測試是**靜默**的。"""
        install_mod.generate_manifest(str(tmp_path))
        table = manifest_mod.load_table(
            str(tmp_path / ".agents" / "portable-manifest.txt"))
        for t in ("tests/test_scanner.py", "tests/test_sync.py",
                  "tests/test_edit_result.py", "tests/test_install.py"):
            assert manifest_mod.mark_in(t, table) == "copy", t

    def test_the_generated_table_leaves_room_for_the_new_repo(
            self, install_mod, tmp_path):
        """產到框架列為止,底下留給人補。

        分類是**決定**,不是安裝器推導得出來的事實:
        「這個測試屬於框架還是專案」沒有任何機器答得出來。
        """
        install_mod.generate_manifest(str(tmp_path))
        body = open(str(tmp_path / ".agents" / "portable-manifest.txt"),
                    encoding="utf-8").read()
        assert "本 repo 自己的檔案" in body, "產出的表沒有留下「這裡由人補」的界線"


class TestTheInstallerProducesThePortableAuthorityLayer:
    """票 58 D3 —— 執行 `F-065:1115`(標「未做,待裁決」的框架待辦)。

    ## 在此之前,裝出來的 repo 沒有 `.githooks/`

    `install_hook()` 只寫 `.git/hooks/pre-commit`,而**那個目錄依 git 設計
    不進版控** —— clone 拿不到它。於是 `bootstrap.sh` 宣稱的那條路
    (「hook 進版控,靠一行 config 指過去」)在裝出來的 repo 上**不存在**:
    那一步實際是「先手工造一個 hook,再跑一行 config」。

    > **本組測試守的是:那一步從此只剩「一行 config」。**

    ## ⚠ 本票不關掉 ADR 0007 那個缺口

    `ADR 0007:19-22` 已經寫著 `core.hooksPath` 只是把「複製一個檔案」換成
    「跑一行 config」,**沒有消除那一步**;`:33` 寫著三個偵測點都碰不到
    「clone 下來直接手動 commit 的人」。**本票對他零影響。**
    受益的是**會跑 `bootstrap.sh` 的人** —— 在他身上,`ADR 0007:20` 那句
    **第一次成為真的**。

    ## 甲的裁決是 C:產 + 不設 config + 續寫 `.git/hooks/`

    設 config 是**這台機器的 local 狀態**,不是 repo 的內容;install 設了它,
    「裝好了」在兩台機器上意思會不同。而續寫 `.git/hooks/` 讓
    `authoritative_layer()`(沒設 hooksPath 就查那裡)在安裝當下就判「已安裝」——
    不續寫的話,安裝的強制驗證會**假失敗**。
    """

    HOOK_REL = ".githooks/pre-commit"

    def _repo(self, tmp_path, name):
        import subprocess
        repo = tmp_path / name
        repo.mkdir()
        for c in ("init -q", "config user.email t@t", "config user.name t"):
            subprocess.run(["git"] + c.split(), cwd=str(repo), capture_output=True)
        return repo

    def test_it_produces_the_versioned_hook_and_bootstrap(self, install_mod,
                                                          tmp_path):
        """**核心紅燈。** 兩個檔都要產,少一個那條路就還是斷的。"""
        target = self._repo(tmp_path, "t1")
        assert hasattr(install_mod, "install_portable_layer"), (
            "安裝器不會產進版控的那一半 —— F-065:1115 的待辦仍未執行")
        install_mod.install_portable_layer(str(target))
        assert (target / ".githooks" / "pre-commit").exists(), \
            "沒產 .githooks/pre-commit —— clone 拿不到 hook,bootstrap 指向空目錄"
        assert (target / "bootstrap.sh").exists(), \
            "沒產 bootstrap.sh —— 下一個 clone 不知道要跑什麼"

    def test_both_hooks_are_byte_identical(self, install_mod, tmp_path):
        """兩支必須逐位元組相同。

        不同的話,走 `core.hooksPath` 與走 `.git/hooks/` 的判定會不一樣,
        而**哪一支會跑取決於一行本機 config** —— 那是票 27 的整件事。
        """
        target = self._repo(tmp_path, "t2")
        install_mod.install_hook(str(target))
        install_mod.install_portable_layer(str(target))
        a = open(str(target / ".git" / "hooks" / "pre-commit"),
                 encoding="utf-8").read()
        b = open(str(target / ".githooks" / "pre-commit"), encoding="utf-8").read()
        assert a == b, "兩支 hook 內容不同 —— 走哪條路徑判定會不一樣"

    def test_bootstrap_comes_from_the_source_file_not_a_second_copy(
            self, install_mod, tmp_path):
        """**單一來源。** `bootstrap.sh` 的內容要從來源檔讀,不得在 install.py
        裡再寫一份常數。

        兩份的話就是**同一個事實有兩個可寫的位置**
        (`legacy-no-redlight.txt:12` 的同一條規矩),而下一次改 bootstrap
        會漏掉其中一份 —— 漏掉的那一份正是出貨給下游的那一份。
        """
        target = self._repo(tmp_path, "t3")
        install_mod.install_portable_layer(str(target))
        produced = open(str(target / "bootstrap.sh"), encoding="utf-8").read()
        source = open(os.path.join(install_mod.SRC_ROOT, "bootstrap.sh"),
                      encoding="utf-8").read()
        assert produced == source, "產出的 bootstrap.sh 與來源不同 —— 有第二份在別處"

    def test_the_produced_bootstrap_carries_the_three_checks(self, install_mod,
                                                             tmp_path):
        """**超集斷言(票 58 的硬理由)。**

        D3 之後安裝器開始產 `bootstrap.sh`,而下游那份是手寫的;
        `bootstrap.sh` 標 `skip`,兩份**永遠不會自動對齊**。
        上游若少一道,下游將來重跑 install 就會被**降級** ——
        丟掉它自己那三道 fail-closed,而且完全無聲。
        """
        target = self._repo(tmp_path, "t4")
        install_mod.install_portable_layer(str(target))
        body = open(str(target / "bootstrap.sh"), encoding="utf-8").read()
        for needle, name in (('[ ! -f "$hook" ]', "缺 hook 檔"),
                             ('[ -z "$mode" ]', "不在 index"),
                             ('[ "$mode" != "100755" ]', "mode 不對")):
            assert needle in body, (
                "產出的 bootstrap.sh 少了「%s」那一道 —— 下游重跑 install 會被降級"
                % name)

    def test_the_versioned_hook_is_staged_executable(self, install_mod, tmp_path):
        """**D0 量到的那一格,在安裝器這一側。**

        `os.chmod` 不夠:Windows 沒有 POSIX 執行位元,而 `filemode=false` 時
        git 一律把新檔記成 `100644`,**不看檔案系統**。
        唯一的解是明確寫 index 的 mode。

        Linux 上 git 不執行沒有執行位元的 hook,**而且不出聲** ——
        所以這一格錯了,裝出來的 repo 在 CI 上是靜默沒有權威層的。
        """
        import subprocess
        target = self._repo(tmp_path, "t5")
        install_mod.install_portable_layer(str(target))
        subprocess.run(["git", "add", "-A"], cwd=str(target), capture_output=True)
        assert hasattr(install_mod, "stage_hook_executable"), \
            "安裝器沒有把 index mode 設成 100755 的那一步"
        install_mod.stage_hook_executable(str(target))
        p = subprocess.run(["git", "ls-files", "-s", "--", self.HOOK_REL],
                           cwd=str(target), capture_output=True)
        rec = p.stdout.decode("utf-8", "replace").strip()
        assert rec, "%s 不在 index 裡" % self.HOOK_REL
        assert rec.split()[0] == "100755", (
            "index mode 是 %s,不是 100755 —— Linux 上 git 不會執行它,且不出聲"
            % rec.split()[0])

    def test_the_installer_does_not_set_hookspath(self, install_mod, tmp_path):
        """**甲的裁決 C 的釘子。**

        `core.hooksPath` 是 local config,**不隨 clone 走**(ADR 0007:19)。
        install 設了它,等於把這台機器的狀態混進安裝產物,而下一個 clone
        拿不到 —— 「裝好了」在兩台機器上意思不同。那一行留給人跑 bootstrap。

        **這一條驗的是本組函式,不是整支 `main()`** —— 端到端由 CI 的
        淨室驗證(`verify_gates`,每次 CI 跑真安裝)守著。誠實寫出來,
        免得它被讀成「已證明 main() 不設 config」。
        """
        import subprocess
        target = self._repo(tmp_path, "t6")
        install_mod.install_portable_layer(str(target))
        subprocess.run(["git", "add", "-A"], cwd=str(target), capture_output=True)
        install_mod.stage_hook_executable(str(target))
        p = subprocess.run(["git", "config", "--local", "--get", "core.hooksPath"],
                           cwd=str(target), capture_output=True)
        assert p.stdout.decode("utf-8", "replace").strip() == "", (
            "安裝器設了 core.hooksPath —— 那是 local 狀態,不是安裝產物")

    def test_the_local_hook_is_still_written(self, install_mod, tmp_path):
        """**反控:C 不是 B。**

        只產 `.githooks/` 而停寫 `.git/hooks/`,又不設 config 的話,
        `authoritative_layer()` 會去查 `.git/hooks/pre-commit`(沒設 hooksPath
        就查那裡)—— 找不到 → `install.py:328` 的強制驗證 **raise SystemExit**,
        安裝當場失敗。兩支並存才是票 27 裁過的正解。
        """
        target = self._repo(tmp_path, "t7")
        install_mod.install_hook(str(target))
        install_mod.install_portable_layer(str(target))
        assert (target / ".git" / "hooks" / "pre-commit").exists(), \
            "停寫 .git/hooks/pre-commit —— 沒設 hooksPath 時安裝驗證會假失敗"


def _lines(path):
    return [l.strip() for l in
            open(str(path), encoding="utf-8").read().splitlines() if l.strip()]


class TestGitignoreDedupIsLineExact:
    """票 78 —— 安裝器對 `.gitignore` 的查重必須是**行精確**,不是子字串。

    ## 病灶

    `install.py` 舊寫法是 `[p for p in GITIGNORE_FRAMEWORK if p not in have]`
    —— `have` 是**整檔內容的字串**。於是檔裡任何位置出現那串字元(例如一行
    註解「keep .env.example」)就當成「已經有了」,**真的防護行不補**。

    > **查重要問的是「這個 pattern 行存不存在」,
    > 而子字串答的是「這串字元出現過沒有」—— 問錯對象。**

    失效方向是 `F-062` 要防的那一邊:**裝出來的 repo 第一個放進去的秘密沒人守**,
    而且**完全靜默**。

    ## 三條反控,缺一不可

    | | 驗什麼 | 少了它會怎樣 |
    |---|---|---|
    | ① | 註解裡有那串字 → 真的防護行**仍被補上** | 這是病灶本身 |
    | ② | 已有真的那一行 → **不重複追加** | 一個「一律追加」的實作也會讓 ① 綠 |
    | ③ | 無 / 空 `.gitignore` → 兩組清單**全部**補上 | 一個「什麼都不補」的實作也會讓 ② 綠 |

    **三條互相封住對方的退化解** —— 這是本組存在的理由,不是湊數。
    """

    def _state(self, install_mod, tmp_path, initial=None):
        if initial is not None:
            open(str(tmp_path / ".gitignore"), "w", encoding="utf-8").write(initial)
        install_mod.generate_state(str(tmp_path))
        return tmp_path / ".gitignore"

    def test_a_comment_mentioning_the_pattern_does_not_suppress_the_real_line(
            self, install_mod, tmp_path):
        """① **病灶本身。** 註解提到那串字,不等於那條防護在。

        取 `.env` 當樣本的理由:它是本票與 `F-062` 逐字點名的那一個
        (「裝出來的 repo 第一個放進去的秘密」),而且它**不是憑證副檔名**
        —— 副檔名字面會被本 repo 自己的洩漏偵測擋下(票 73 / 票 78 的先例)。
        """
        ignore = self._state(install_mod, tmp_path,
                             "# keep .env.example around for docs\n")
        assert ".env" in _lines(ignore), (
            "註解裡出現 .env 字樣就不補真的 .env 行 —— 查重是子字串,不是行。\n"
            "  現況:%r" % _lines(ignore))

    def test_an_existing_real_line_is_not_appended_twice(
            self, install_mod, tmp_path):
        """② **反控:查重的本意不得丟。**

        少了這條,一個「一律追加」的實作也會讓 ① 綠 ——
        而重複的 ignore 行雖然無害,卻會讓下一次有人讀這個檔時
        以為安裝器壞了,然後去「修」一個沒有壞的東西。
        """
        ignore = self._state(install_mod, tmp_path, ".env\n")
        assert _lines(ignore).count(".env") == 1, (
            ".env 被追加了第二次:%r" % _lines(ignore))

    @pytest.mark.parametrize("initial", [None, ""])
    def test_an_absent_or_empty_gitignore_gets_both_lists_in_full(
            self, install_mod, tmp_path, initial):
        """③ **反控:兩組清單【全部】補上,不是補一部分。**

        少了這條,一個「什麼都不補」的實作也會讓 ② 綠。

        **枚舉,不抽查** —— 兩組清單是**封閉且可窮舉**的集合
        (`CLAUDE.md` 常駐檢查項:封閉集合用枚舉,比對的漏是未知的,
        枚舉的漏是不存在的)。
        """
        ignore = self._state(install_mod, tmp_path, initial)
        got = _lines(ignore)
        want = list(install_mod.GITIGNORE_FRAMEWORK) + list(install_mod.GITIGNORE_SECRETS)
        missing = [p for p in want if p not in got]
        assert not missing, "空 / 無 .gitignore 的新 repo 少了 %d 條:%r" % (
            len(missing), missing)

    def test_every_entry_of_both_lists_survives_the_comment_case(
            self, install_mod, tmp_path):
        """①的枚舉版:**每一條**都要在,不只 `.env`。

        註解只提到 `.env`,但子字串查重會讓**任何**「碰巧是註解子字串」的
        條目一起消失。逐條驗,免得下一次有人在範本 `.gitignore` 裡
        寫了一行提到別條的註解,而我們只守住了 `.env` 那一條。
        """
        ignore = self._state(install_mod, tmp_path,
                             "# keep .env.example around\n"
                             "# 產生物:__pycache__/ 之類的東西不要進版控\n")
        got = _lines(ignore)
        want = list(install_mod.GITIGNORE_FRAMEWORK) + list(install_mod.GITIGNORE_SECRETS)
        missing = [p for p in want if p not in got]
        assert not missing, "註解吃掉了 %d 條真防護行:%r" % (len(missing), missing)


# ─────────────────────────────────────────────────────────────────────────────
# 票 145 Station 3g-1b 紅燈 —— 安裝範本(〈四十八〉48.1 第 6 點;〈五十〉50.1)
#
# 合約:安裝器只在**非 canonical** 路徑 `.agents/evidence-policy.template.json` 寫範本(內容 = 框架能力邊界常數),
# 並在 `docs/decisions-pending.md` 加 evidence policy 初始化的待決項;canonical `.agents/evidence-policy.json`
# **只有人**放上去並 commit 才存在。
# 下文 `<BASELINE>` = 7a15ea081da1bf23cc79e04aef76065438f65219(S3G2)。
#
# **呼叫真的 `install.main()`**,在 tmp 目錄裝一個新 repo(module 範圍只裝一次,三支共用)。
# `install.main()` 會往 `sys.path` 插入目標 repo 的 hooks 目錄、從 `sys.modules` 移除 `gate`
# (`.claude/portable/install.py:364-366`)—— fixture 先存再還原,不讓它漏到其他測試。
# **不斷言範本「已提交」或「未提交」**(〈五十〉50.1 第 2 點:那不是本票裁決的需求)。
# 本段 helper 全部新寫;既有 helper(`_load`)只呼叫、不修改。
# ─────────────────────────────────────────────────────────────────────────────

_G_POLICY_FILE = ".agents/evidence-policy.json"
_G_TEMPLATE_FILE = ".agents/evidence-policy.template.json"
_G_TEST_X = ("tests/test_x.py::test_a", "tests/test_x.py::test_b")


@pytest.fixture(scope="module")
def g3_installed_repo(tmp_path_factory):
    """`install.main(<tmp>/repo)` 裝好的新 repo(真安裝)。產出 repo 路徑(pathlib.Path)。

    票 146 3g(G-1 / H-6 隔離契約第 3 點):USERPROFILE 與 HOME 在 `install.main` **之前**指到 tmp 家目錄
    (含空的 `.claude`),並涵蓋整個 module 的使用期 —— 後續 node 仍會呼叫安裝目標的 gate。
    真實使用者層因此不被讀寫。"""
    import sys
    base = tmp_path_factory.mktemp("g3-install")
    target = base / "repo"
    home = tmp_path_factory.mktemp("g3-home")
    (home / ".claude").mkdir()
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("USERPROFILE", str(home))
        mp.setenv("HOME", str(home))
        mp.setattr(sys, "path", list(sys.path))
        if "gate" in sys.modules:
            mp.setitem(sys.modules, "gate", sys.modules["gate"])
        mod = _load("install_for_g3_template", "install.py")
        # 票 169 D4 例外(沙盒兩段式):target 由沙盒建立函式親手建立;候選根目錄在本 fixture 的 tmp 內。
        # CANDIDATES_DIR 也指到 tmp —— 萬一走到一般路徑,也不會寫到上游的 `.dev/install-candidates/`。
        mp.setattr(mod, "CANDIDATES_DIR", str(base / "candidates-not-used"))
        sandbox = mod.create_disposable_repo(str(target), str(base / "install-candidates"))
        _g3_bootstrap_like_setup(target)
        # 票 156 D-6:事前檢查換成一律通過的替身。system-site venv 一定帶到額外套件,
        # 完整身分檢查不可能過 —— 「寫入前就失敗」只由 RT9 / RT10 驗。
        # `raising=False`:本站(實作前)install 還沒有 `_run_target_identity`。
        mp.setattr(mod, "_run_target_identity", lambda *a, **k: (True, "g3 stub"), raising=False)
        mod.install_disposable(sandbox)
        yield target
    finally:
        mp.undo()


def _g3_bootstrap_like_setup(target):
    """票 156 D-6 (A):照 G4 新下游流程,在 install 之前先備好 target ——
    `git init`、`.git/info/exclude` 登記 `.venv-gates/`、建一個**真的** venv
    (`system_site_packages=True, with_pip=False`,離線)。

    exclude 要先登記:target 的 `.gitignore` 由 install 產生,而 install 的
    `git add -A` 在那之前就會跑;不先排除的話,整個 venv 會被收進安裝提交。
    提交身分沿用 install 自己的設定值(`install.py:629-630`)——
    target 已有 `.git` 時 install 不再設它。
    """
    import subprocess
    import venv
    target.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q"], ["config", "user.email", "gate@local"], ["config", "user.name", "gate"]):
        subprocess.run(["git"] + args, cwd=str(target), capture_output=True, check=True)
    exclude = target / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with open(str(exclude), "a", encoding="utf-8", newline="\n") as f:
        f.write(".venv-gates/\n")
    venv.EnvBuilder(system_site_packages=True, with_pip=False).create(str(target / ".venv-gates"))


def _g_load_from(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _GInstallItem(pytest.Item):
    """真的 `pytest.Item` 子類;只帶 nodeid(producer 以 isinstance 判斷)。"""

    def runtest(self):
        pass


def _g_install_item(nodeid):
    it = object.__new__(_GInstallItem)
    it._nodeid = nodeid
    it.name = nodeid.split("::")[-1]
    return it


class _GSys(object):
    """conftest 所見的 `sys` 替身:版本固定為 3.11、`flags.optimize` 為 0,其他屬性轉給真的 `sys`。"""

    def __init__(self):
        import sys as real
        import types
        self._real = real
        self.version_info = (3, 11, 0, "final", 0)
        self.flags = types.SimpleNamespace(optimize=0)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _GPluginManager(object):
    def __init__(self, name_plugins):
        self._name_plugins = list(name_plugins)

    def list_name_plugin(self):
        return list(self._name_plugins)

    def list_plugin_distinfo(self):
        return []

    def is_blocked(self, name):
        return False

    def get_plugin(self, name):
        return dict(self._name_plugins).get(name)

    def has_plugin(self, name):
        return self.get_plugin(name) is not None


def _g_drive_fixed_command(c, root):
    """依 pytest 9.1.1 的呼叫順序驅動**安裝出來的** `tests/conftest.py`,模擬一次固定全套
    `python -X utf8 -m pytest -q`:tests/test_x.py 的兩個身分全收集、全 passed、exit 0;
    選項全部關閉、`override_ini == ["strict_markers=true"]`、`inipath` 為 `pyproject.toml`;
    plugin 只有 `_pytest` 內建與 root conftest。"""
    import types
    files = {"tests/test_x.py": list(_G_TEST_X)}
    for path, ids in sorted(files.items()):
        report = types.SimpleNamespace(nodeid=path, result=[_g_install_item(n) for n in ids],
                                       failed=False, passed=True, skipped=False, outcome="passed")
        collector = types.SimpleNamespace(nodeid=path, path=root / path)
        gen = c.pytest_make_collect_report(collector)
        next(gen)
        try:
            gen.send(report)
        except StopIteration:
            pass
        c.pytest_collectreport(report)
    option_values = {"lf": False, "last_failed_no_failures": "all", "stepwise": False, "stepwise_skip": False,
                     "maxfail": None, "collectonly": False, "setuponly": False, "setupplan": False,
                     "runxfail": False, "pythonwarnings": None, "trace": False, "usepdb": False,
                     "override_ini": ["strict_markers=true"], "inifilename": None, "pyargs": False}
    option = types.SimpleNamespace(**option_values)
    pm = _GPluginManager([("main", types.ModuleType("_pytest.main")),
                          (os.path.join(str(root), "tests", "conftest.py"), c)])
    config = types.SimpleNamespace(
        args=["tests"], args_source=pytest.Config.ArgsSource.TESTPATHS, rootpath=root,
        invocation_params=types.SimpleNamespace(args=("-q",), plugins=None, dir=root),
        option=option, pluginmanager=pm, inipath=root / "pyproject.toml",
        getoption=lambda name, default=None, skip=False: getattr(option, name, default))
    selected = [n for ids in files.values() for n in ids]
    session = types.SimpleNamespace(items=[_g_install_item(n) for n in selected],
                                    testscollected=len(selected), config=config,
                                    shouldstop=False, shouldfail=False)
    c.pytest_collection_finish(session)
    for nodeid in selected:
        for when in ("setup", "call", "teardown"):
            c.pytest_runtest_logreport(types.SimpleNamespace(
                nodeid=nodeid, fspath=nodeid.split("::", 1)[0], when=when, outcome="passed",
                passed=True, failed=False, skipped=False))
    c.pytest_sessionfinish(session, 0)


class TestEvidencePolicyTemplate:

    def test_g3_install_writes_the_template_outside_the_canonical_path(self, g3_installed_repo, monkeypatch):
        """I1(〈五十〉50.1 第 3 點)。分類:behavior-red。

        `install.main(<tmp 新 repo>)` 之後:`.agents/evidence-policy.template.json` 存在;
        `.agents/evidence-policy.json`(canonical)**不存在**。
        再以安裝出來的**真實** producer(`tests/conftest.py`)與 consumer(`.claude/hooks/redlight.py`)驗證:
        在該 repo 提交一份 `pyproject.toml`(與 install.main 自己的 commit 同樣以 `--no-verify` 提交,
        `.claude/portable/install.py:520, :526`)後,模擬一次固定全套(版本事實固定為 3.11 / 9.1.1)——
        session 合格且為 A,但 `file_coverage` 不得為 `"true"`:範本位於非 canonical path,
        無論是否 tracked / committed,都不得成為 evidence authority。
        BASELINE 上失敗的原因:`<BASELINE>:.claude/portable/install.py:497-530` 不寫任何範本。
        """
        import subprocess
        root = g3_installed_repo
        assert (root / _G_TEMPLATE_FILE).is_file(), "安裝器沒有寫 %s" % _G_TEMPLATE_FILE
        assert not (root / _G_POLICY_FILE).exists(), "安裝器寫了 canonical policy —— 那等於自動信任"
        with open(str(root / "pyproject.toml"), "w", encoding="utf-8", newline="\n") as f:
            f.write(u'[tool.pytest.ini_options]\ntestpaths = ["tests"]\naddopts = "-ra --strict-markers"\n')
        for args in (["add", "pyproject.toml"], ["commit", "-q", "--no-verify", "-m", "g3 pyproject"]):
            subprocess.run(["git"] + args, cwd=str(root), capture_output=True, check=True)
        c = _g_load_from(root / "tests" / "conftest.py", "conftest_in_installed_repo_g3")
        assert c._redlight is not None, "安裝出來的 conftest 載不到 redlight"
        monkeypatch.setattr(c, "sys", _GSys(), raising=False)
        monkeypatch.setattr(pytest, "__version__", "9.1.1")
        _g_drive_fixed_command(c, c._ROOT)
        rl = _g_load_from(root / ".claude" / "hooks" / "redlight.py", "redlight_in_installed_repo_g3")
        runs = rl.load_runs(str(c._ROOT))
        assert runs, runs
        run = runs[-1]
        assert rl.validate_session(run) == [], run
        assert rl.run_state(run) == "A", run
        got = rl.file_coverage(run, "tests/test_x.py")
        assert got != "true", got

    def test_g3_the_template_lists_exactly_the_capability_boundary(self, g3_installed_repo):
        """I2(〈五十〉50.1 第 3 點)。分類:behavior-red。

        範本為 schema `"monkeyleash.evidence-policy"` v1;`python_versions` / `pytest_versions` / `dists`
        分別等於安裝出來的 redlight 的框架能力邊界常數(`KNOWN_PYTHON_VERSIONS` / `KNOWN_PYTEST_VERSIONS` /
        `KNOWN_DISTS`);`config_file` 屬 `FRAMEWORK_CONFIG_FILES`。常數以 getattr 取得,取不到 ⇒ 失敗。
        BASELINE 上失敗的原因:沒有範本檔(`<BASELINE>:.claude/portable/install.py:497-530`)。
        """
        import json
        root = g3_installed_repo
        path = root / _G_TEMPLATE_FILE
        assert path.is_file(), "安裝器沒有寫 %s" % _G_TEMPLATE_FILE
        template = json.loads(path.read_text(encoding="utf-8"))
        rl = _g_load_from(root / ".claude" / "hooks" / "redlight.py", "redlight_for_template_g3")
        assert template.get("schema") == "monkeyleash.evidence-policy" and template.get("version") == 1, template
        assert template.get("python_versions") == list(getattr(rl, "KNOWN_PYTHON_VERSIONS")), template
        assert template.get("pytest_versions") == list(getattr(rl, "KNOWN_PYTEST_VERSIONS")), template
        assert template.get("dists") == [list(d) for d in getattr(rl, "KNOWN_DISTS")], template
        assert template.get("config_file") in getattr(rl, "FRAMEWORK_CONFIG_FILES"), template

    def test_g3_decisions_pending_asks_to_initialize_the_policy(self, g3_installed_repo):
        """I3(〈五十〉50.1 第 3 點)。分類:behavior-red。

        `docs/decisions-pending.md` 含 evidence policy 初始化的待決項,且點名 canonical 路徑
        `.agents/evidence-policy.json`。
        BASELINE 上失敗的原因:`<BASELINE>:.claude/portable/install.py:386-422` 的待決項沒有 evidence policy。
        """
        path = g3_installed_repo / "docs" / "decisions-pending.md"
        assert path.is_file(), "安裝器沒有寫 docs/decisions-pending.md"
        body = path.read_text(encoding="utf-8")
        assert "evidence policy" in body.lower(), body
        assert _G_POLICY_FILE in body, body


# ─────────────────────────────────────────────────────────────────────────────
# 票 146 第三站 3g 紅燈(S3g-146-1)—— 安裝器最小 policy(G-2)、R10 演習(G-3)、policy-only 通道(H-6)
#
# 契約在票 146〈3g 契約與紅燈〉。全部經 `g3_installed_repo`(USERPROFILE / HOME 已指到 tmp 家目錄);
# 會改目標狀態的 node 進入時記 SHA,finally `git reset --hard` 回去並清掉自己放的檔。
# 寫入家目錄前一律先確認它是隔離出來的 tmp(`_t146_isolated_claude_root`),否則拒絕。
# ─────────────────────────────────────────────────────────────────────────────

_T146_ALLOW = ".agents/extension-allowlist.json"
_T146_INV = ".agents/extension-inventory.json"
# 票 156 S3b:改成新指令(啟動器)。T146-56 / T146-58(a-none) 因此轉紅 ——
# 它們拿的是**上游** `.claude/settings.json` 的 hook 指令,實作站改了 settings.json 才轉綠。
_T146_HOOK = 'sh "$CLAUDE_PROJECT_DIR/.claude/bin/gatepy" "$CLAUDE_PROJECT_DIR/.claude/hooks/gate.py"'
_T146_ALLOW_KEYS = {"schema", "version", "dev_mod_files", "user_skill_plugins", "user_commands",
                    "project_settings_hook_commands", "mcp_json_servers"}
_T146_TRIGGER = "docs/adr/verify-trigger.md"


def _t146_git(root, *args, **kw):
    import subprocess
    return subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, **kw)


def _t146_isolated_claude_root():
    """隔離出來的 `<home>/.claude`。家目錄不是 `g3_installed_repo` 的 tmp ⇒ 拒絕(不碰真實使用者層)。"""
    import pathlib
    home = os.path.expanduser("~")
    assert os.environ.get("USERPROFILE") == home and os.environ.get("HOME") == home, \
        "USERPROFILE / HOME / expanduser 不一致 —— 拒絕寫入家目錄"
    assert os.path.basename(home).startswith("g3-home"), "家目錄沒有隔離 —— 拒絕碰真實使用者層"
    return pathlib.Path(home) / ".claude"


def _t146_hook_commands(settings_path):
    """settings.json 的 hooks 內全部 command 字串(出現順序、去重)。"""
    import json
    with open(str(settings_path), encoding="utf-8") as f:
        doc = json.load(f)
    out = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "command" and isinstance(v, str):
                    if v not in out:
                        out.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc.get("hooks"))
    return out


def _t146_set_stage(root, stage):
    import json
    with open(str(root / ".dev" / "pipeline.json"), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"current_stage": stage, "feature": "t146", "ticket_id": None, "updated": ""},
                           ensure_ascii=False, indent=2) + "\n")


def _t146_write_trigger(root):
    p = root / _T146_TRIGGER
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes("觸發一次 commit 用(t146)\n".encode("utf-8"))
    return p


def _t146_pre_commit(root):
    """票 156 S4e-2(D-S4-1):用 target 自己的 `.venv-gates` 直譯器跑 gate —— gate-B 只認它。
    venv 由 `_g3_bootstrap_like_setup` 建好(真的 venv);候選順序照 gatepy。不繞過、不替換身分檢查。"""
    import subprocess
    cands = [root / ".venv-gates" / "Scripts" / "python.exe", root / ".venv-gates" / "bin" / "python"]
    py = next((c for c in cands if c.is_file()), None)
    assert py is not None, "target 沒有 .venv-gates 直譯器:%s" % cands
    p = subprocess.run([str(py), os.path.join(".claude", "hooks", "gate.py"), "--pre-commit"],
                       cwd=str(root), capture_output=True)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def _t146_plant_bucket(claude_root):
    """在隔離 claude_root/skills/synced 放合法 bucket + marker 兩筆;回 {邏輯路徑: sha256}。"""
    import hashlib
    base = claude_root / "skills" / "synced"
    (base / "vgbucket").mkdir(parents=True)
    skill = b"# verify_gates r10\n"
    marker = b"vgbucket\n"
    (base / "vgbucket" / "SKILL.md").write_bytes(skill)
    (base / ".bucket-vgbucket").write_bytes(marker)
    return {"skills/<bucket>/SKILL.md": hashlib.sha256(skill).hexdigest(),
            "skills/.bucket-<bucket>": hashlib.sha256(marker).hexdigest()}


def _t146_unplant(claude_root):
    import shutil
    if (claude_root / "skills").exists():
        shutil.rmtree(str(claude_root / "skills"))


def _t146_dump(doc):
    import json
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


class TestTicket146InstallPolicy:
    """票 146 3g:安裝器寫最小 policy 並隨第一個安裝 commit 進 HEAD;R10 演習;policy-only 通道。"""

    def test_t146_56_install_commits_minimal_policy(self, g3_installed_repo):
        """T146-56(behavior-red):兩份 canonical policy 存在、tracked、HEAD blob == 工作樹;inventory 為合法空;
        allowlist 七鍵、四個 list 欄位為 []、hook 清單 == 目標 settings.json 的 command;無 BOM、無 CR、單一 LF。
        BASELINE 紅因:安裝器不寫這兩份檔(`install.write_extension_policy` 不存在)。"""
        import json
        root = g3_installed_repo
        for rel in (_T146_ALLOW, _T146_INV):
            assert (root / rel).is_file(), "安裝器沒有寫 %s" % rel
        tracked = _t146_git(root, "ls-files", check=True).stdout.decode("utf-8").split("\n")
        for rel in (_T146_ALLOW, _T146_INV):
            assert rel in tracked, (rel, "沒有進 HEAD")
            head = _t146_git(root, "rev-parse", "HEAD:" + rel, check=True).stdout.decode().strip()
            wt = _t146_git(root, "hash-object", rel, check=True).stdout.decode().strip()
            assert head == wt, (rel, head, wt)
            raw = (root / rel).read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf") and b"\r" not in raw, rel
            assert raw.endswith(b"\n") and not raw.endswith(b"\n\n"), rel
        inv = json.loads((root / _T146_INV).read_text(encoding="utf-8"))
        assert inv == {"schema": "monkeyleash.extension-inventory", "version": 1, "entries": []}, inv
        allow = json.loads((root / _T146_ALLOW).read_text(encoding="utf-8"))
        assert set(allow) == _T146_ALLOW_KEYS, sorted(allow)
        assert allow["schema"] == "monkeyleash.extension-allowlist" and allow["version"] == 1, allow
        for k in ("dev_mod_files", "user_skill_plugins", "user_commands", "mcp_json_servers"):
            assert allow[k] == [], (k, allow[k])
        hooks = _t146_hook_commands(root / ".claude" / "settings.json")
        assert allow["project_settings_hook_commands"] == hooks == [_T146_HOOK], (allow, hooks)

    def test_t146_57_decisions_pending_names_installer_policy(self, g3_installed_repo):
        """T146-57(behavior-red):decisions-pending 點名兩個 policy 路徑並寫「未登記任何使用者擴充」。
        BASELINE 紅因:待決項沒有這一段。"""
        body = (g3_installed_repo / "docs" / "decisions-pending.md").read_text(encoding="utf-8")
        assert _T146_ALLOW in body and _T146_INV in body, body
        assert u"未登記任何使用者擴充" in body, body

    @pytest.mark.parametrize("case", ["a-none", "b-valid-both", "c-only-allowlist", "d-allowlist-schema",
                                      "e-inventory-entry-invalid"])
    def test_t146_58_write_extension_policy_keeps_valid_refuses_partial_or_invalid(self, install_mod, tmp_path, case):
        """T146-58(behavior-red):都不存在 ⇒ 產生;兩份合法 ⇒ 保留不覆寫;只有一份 / 任一不合法 ⇒ SystemExit、不寫任何檔。
        BASELINE 紅因:`install.write_extension_policy` 不存在(AttributeError)。"""
        import json
        import shutil
        fn = getattr(install_mod, "write_extension_policy")
        target = tmp_path / "target"
        (target / ".claude" / "hooks").mkdir(parents=True)
        (target / ".agents").mkdir()
        src_root = os.path.join(HERE, "..")
        shutil.copy2(os.path.join(src_root, ".claude", "hooks", "redlight.py"),
                     str(target / ".claude" / "hooks" / "redlight.py"))
        shutil.copy2(os.path.join(src_root, ".claude", "settings.json"), str(target / ".claude" / "settings.json"))
        allow_p, inv_p = target / _T146_ALLOW, target / _T146_INV
        good_allow = {"schema": "monkeyleash.extension-allowlist", "version": 1, "dev_mod_files": [],
                      "user_skill_plugins": [], "user_commands": [],
                      "project_settings_hook_commands": [_T146_HOOK], "mcp_json_servers": []}
        good_inv = {"schema": "monkeyleash.extension-inventory", "version": 1,
                    "entries": [{"path": "skills/<bucket>/SKILL.md", "sha256": "a" * 64, "note": "t146"}]}
        if case == "a-none":
            res = fn(str(target))
            assert res[2] is True, res
            assert json.loads(inv_p.read_text(encoding="utf-8")) == \
                {"schema": "monkeyleash.extension-inventory", "version": 1, "entries": []}
            allow = json.loads(allow_p.read_text(encoding="utf-8"))
            assert set(allow) == _T146_ALLOW_KEYS and allow["project_settings_hook_commands"] == [_T146_HOOK], allow
            for p in (allow_p, inv_p):
                raw = p.read_bytes()
                assert b"\r" not in raw and raw.endswith(b"\n") and not raw.endswith(b"\n\n"), p
            return
        if case == "b-valid-both":
            allow_p.write_bytes(_t146_dump(good_allow))
            inv_p.write_bytes(_t146_dump(good_inv))
            before = (allow_p.read_bytes(), inv_p.read_bytes())
            res = fn(str(target))
            assert res[2] is False, res
            assert (allow_p.read_bytes(), inv_p.read_bytes()) == before
            return
        if case == "c-only-allowlist":
            allow_p.write_bytes(_t146_dump(good_allow))
        elif case == "d-allowlist-schema":
            bad = dict(good_allow, schema="wrong.schema")
            allow_p.write_bytes(_t146_dump(bad))
            inv_p.write_bytes(_t146_dump(good_inv))
        else:
            bad_inv = dict(good_inv, entries=[{"path": "skills/x", "sha256": "a" * 64, "note": "t146"}])
            allow_p.write_bytes(_t146_dump(good_allow))
            inv_p.write_bytes(_t146_dump(bad_inv))
        before = {p: p.read_bytes() for p in (allow_p, inv_p) if p.exists()}
        with pytest.raises(SystemExit):
            fn(str(target))
        after = {p: p.read_bytes() for p in (allow_p, inv_p) if p.exists()}
        assert after == before, case

    def test_t146_59_installed_repo_precommit_passes_under_empty_isolated_home(self, g3_installed_repo):
        """T146-59(正控;BASELINE **綠**):隔離家目錄為空時,安裝出來的 repo 的 pre-commit 放行,且不含 "[R10"。"""
        root = g3_installed_repo
        claude_root = _t146_isolated_claude_root()
        assert not any(claude_root.iterdir()), "隔離 claude_root 不是空的"
        sha = _t146_git(root, "rev-parse", "HEAD", check=True).stdout.decode().strip()
        trigger = None
        try:
            _t146_set_stage(root, "implement")
            trigger = _t146_write_trigger(root)
            _t146_git(root, "add", _T146_TRIGGER, check=True)
            rc, out = _t146_pre_commit(root)
            assert rc == 0, out
            assert "[R10" not in out, out
        finally:
            _t146_git(root, "reset", "-q", "--hard", sha)
            if trigger is not None and trigger.exists():
                trigger.unlink()

    def test_t146_60_installed_repo_blocks_unregistered_synced_bucket(self, g3_installed_repo):
        """T146-60(behavior-red):隔離 claude_root 放 bucket + marker 兩筆 ⇒ rc 1、"[R10/fail-closed]"、
        「未受管入口：synced（額外 2」。BASELINE 紅因:R10 未接線,pre-commit 放行(rc 0)。"""
        root = g3_installed_repo
        claude_root = _t146_isolated_claude_root()
        sha = _t146_git(root, "rev-parse", "HEAD", check=True).stdout.decode().strip()
        trigger = None
        try:
            _t146_plant_bucket(claude_root)
            _t146_set_stage(root, "implement")
            trigger = _t146_write_trigger(root)
            _t146_git(root, "add", _T146_TRIGGER, check=True)
            rc, out = _t146_pre_commit(root)
            assert rc == 1, out
            assert "[R10/fail-closed]" in out and u"未受管入口：synced（額外 2" in out, out
        finally:
            _t146_unplant(claude_root)
            _t146_git(root, "reset", "-q", "--hard", sha)
            if trigger is not None and trigger.exists():
                trigger.unlink()

    def test_t146_60b_policy_only_approval_then_normal_commit_passes(self, g3_installed_repo):
        """T146-60b(behavior-red):獨立佈置兩筆;inventory 寫成那兩筆、**只** stage inventory(trigger 不存在)
        ⇒ pre-commit rc 0 且含 "policy_source=index";走 hook 提交;再 stage trigger ⇒ rc 0、不含 "policy_source=index"。
        BASELINE 紅因:沒有 policy-only 通道,輸出不含 "policy_source=index"。"""
        root = g3_installed_repo
        claude_root = _t146_isolated_claude_root()
        sha = _t146_git(root, "rev-parse", "HEAD", check=True).stdout.decode().strip()
        trigger = root / _T146_TRIGGER
        try:
            planted = _t146_plant_bucket(claude_root)
            _t146_set_stage(root, "implement")
            inv = {"schema": "monkeyleash.extension-inventory", "version": 1,
                   "entries": [{"path": p, "sha256": s, "note": "t146-60b"} for p, s in sorted(planted.items())]}
            inv_path = root / _T146_INV
            inv_path.parent.mkdir(parents=True, exist_ok=True)
            inv_path.write_bytes(_t146_dump(inv))
            _t146_git(root, "add", _T146_INV, check=True)
            staged = [n for n in _t146_git(root, "diff", "--cached", "--name-only", check=True)
                      .stdout.decode("utf-8").split("\n") if n]
            assert staged == [_T146_INV], staged
            assert not trigger.exists(), "trigger 此時不得存在"
            rc, out = _t146_pre_commit(root)
            assert rc == 0, out
            assert "policy_source=index" in out, out
            _t146_git(root, "commit", "-q", "-m", "approve extension inventory (t146-60b)", check=True)
            _t146_write_trigger(root)
            _t146_git(root, "add", _T146_TRIGGER, check=True)
            rc, out = _t146_pre_commit(root)
            assert rc == 0, out
            assert "policy_source=index" not in out, out
        finally:
            _t146_unplant(claude_root)
            _t146_git(root, "reset", "-q", "--hard", sha)
            if trigger.exists():
                trigger.unlink()


# ─────────────────────────────────────────────────────────────────────────────
# 票 156 S3b 紅燈 —— 閘門執行環境的 Python 隔離(RT2 / RT6 / RT8 / RT9 / RT10)
#
# 本段釘住的 install 介面(S3b 定;實作站照此實作):
#   install.HOOK                 = hook-v2-gatepy(LF)
#   install.KNOWN_HOOKS          = {版本 ID: sha256(LF 標準形)}
#   install.GITIGNORE_FRAMEWORK  含 `.venv-gates/`
#   install.verify(target)       以 `<target>/.venv-gates` 的直譯器執行 gate(D-10;不經 sh / gatepy)
#   install._run_target_identity(target)  事前檢查唯一的子行程入口(D-10 / F0c (b))
#   install.rehook(target) -> "updated" | "no-op";拒絕 ⇒ SystemExit
#   install._replace_hook(path, data)     `--rehook` 替換單一檔案的唯一入口(RT8(i) 注入點)
#   CLI:install.py --rehook <target>
#
# 測試不碰真實 repo、不連網。會跑 `install.main` 的一律先把 USERPROFILE / HOME
# 指到 tmp 家目錄(同 `g3_installed_repo`),不讀寫真實使用者層。
# ─────────────────────────────────────────────────────────────────────────────

import hashlib as _t156_hashlib
import stat as _t156_stat
import subprocess as _t156_subprocess
import sys as _t156_sys

_T156_FIXTURES = os.path.join(HERE, "fixtures", "hooks")
_T156_V1 = open(os.path.join(_T156_FIXTURES, "hook-v1-bare-python.sh"), "rb").read()
_T156_V2 = open(os.path.join(_T156_FIXTURES, "hook-v2-gatepy.sh"), "rb").read()
# S3b 以 `sha256sum` 量得(LF 標準形,UTF-8,無 BOM)。
_T156_KNOWN = {
    "hook-v1-bare-python": "eb6ee62cfb31803c26c3547822ba76b8104d111f759a960774d425a6b1f1c807",
    "hook-v2-gatepy": "091c0290f0e9c43441678f3c33391a31d8260c84764c9c86270e688fa1ccd83d",
}
_T156_T = 1000000000 * 10 ** 9      # 固定的過去 mtime(ns)—— 用來看「有沒有被碰過」


class _T156Stop(Exception):
    pass


def _t156_heads(text):
    heads = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        if toks[0] == "exec" and len(toks) > 1:
            toks = toks[1:]
        heads.append(toks[0])
    return heads


def _t156_venv_pythons(target):
    return {os.path.normcase(os.path.abspath(os.path.join(str(target), ".venv-gates", "Scripts", "python.exe"))),
            os.path.normcase(os.path.abspath(os.path.join(str(target), ".venv-gates", "bin", "python")))}


def _t156_fake_venv(target):
    for rel in (("Scripts", "python.exe"), ("bin", "python")):
        p = os.path.join(str(target), ".venv-gates", *rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").close()


def _t156_snapshot(root):
    """target 底下**全部**檔案(含 `.git/`)的 (相對路徑 -> (mode, sha256))。"""
    snap = {}
    for dp, _dn, fns in os.walk(str(root)):
        for fn in fns:
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, str(root)).replace("\\", "/")
            with open(p, "rb") as f:
                data = f.read()
            snap[rel] = (_t156_stat.S_IMODE(os.stat(p).st_mode), _t156_hashlib.sha256(data).hexdigest())
    return snap


def _t156_git(root, *args):
    return _t156_subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, check=True)


def _t156_isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "t156-home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(_t156_sys, "path", list(_t156_sys.path))
    if "gate" in _t156_sys.modules:
        monkeypatch.setitem(_t156_sys.modules, "gate", _t156_sys.modules["gate"])


def _t156_clean_git_target(tmp_path, name="target"):
    t = tmp_path / name
    t.mkdir()
    _t156_git(t, "init", "-q")
    _t156_git(t, "config", "user.email", "t@t")
    _t156_git(t, "config", "user.name", "t")
    (t / "app.txt").write_text("app\n", encoding="utf-8")
    _t156_git(t, "add", "app.txt")
    _t156_git(t, "commit", "-q", "-m", "init")
    return t


class TestT156RT2ExecutableEntriesDoNotStartWithBarePython:
    """RT2(G3 / D-10):四個會實際執行的入口。允許清單不在這裡(G3:改由各站核對)。
    `.githooks/pre-commit` 那一格在 `tests/test_gatepy.py`(下游的那支是下游自己的)。"""

    def test_rt2_install_hook_has_no_bare_python_command(self, install_mod):
        heads = _t156_heads(install_mod.HOOK)
        assert not [h for h in heads if h in ("python", "python3", "py")], heads

    def test_rt2_settings_json_hook_has_no_bare_python_command(self):
        import json
        doc = json.load(open(os.path.join(HERE, "..", ".claude", "settings.json"), encoding="utf-8"))
        cmds = []

        def walk(n):
            if isinstance(n, dict):
                for k, v in n.items():
                    if k == "command" and isinstance(v, str):
                        cmds.append(v)
                    else:
                        walk(v)
            elif isinstance(n, list):
                for v in n:
                    walk(v)
        walk(doc.get("hooks"))
        assert cmds, "settings.json 沒有任何 hook 指令"
        assert not [c for c in cmds if c.split()[0] in ("python", "python3", "py")], cmds

    def test_rt2_verify_runs_gate_with_the_target_venv_interpreter(self, tmp_path, monkeypatch):
        """D-10:`verify()` 執行 gate 的直譯器是 `<target>/.venv-gates` 那一支 ——
        不是 `"python"`、不是 `sys.executable`、**不經 sh 或 gatepy**。"""
        mod = _load("install_t156_verify", "install.py")
        t = tmp_path / "t"
        t.mkdir()
        _t156_fake_venv(t)
        seen = []

        def fake_run(args, cwd, check=True):
            seen.append(list(args))
            raise _T156Stop()
        monkeypatch.setattr(mod, "run", fake_run)
        with pytest.raises(_T156Stop):
            mod.verify(str(t))
        argv = seen[0]
        exe = os.path.normcase(os.path.abspath(argv[0])) if os.path.dirname(argv[0]) else argv[0]
        assert exe in _t156_venv_pythons(t), argv
        assert argv[0] != _t156_sys.executable and argv[0] != "python", argv
        assert os.path.basename(argv[0]) not in ("sh", "sh.exe", "bash", "bash.exe"), argv
        assert not [a for a in argv if "gatepy" in str(a)], argv


class TestT156HookTemplates:

    def test_the_fixture_shas_match_the_recorded_table(self):
        """**綠燈對照**:fixture 與本檔記下的 sha256 一致(表與範本不漂移)。"""
        assert _t156_hashlib.sha256(_T156_V1).hexdigest() == _T156_KNOWN["hook-v1-bare-python"]
        assert _t156_hashlib.sha256(_T156_V2).hexdigest() == _T156_KNOWN["hook-v2-gatepy"]

    def test_install_registers_the_known_hook_table(self, install_mod):
        """第三節第 7 條第 6 點:「版本 ID → sha256」對照表登記在程式裡。"""
        assert getattr(install_mod, "KNOWN_HOOKS", None) == _T156_KNOWN, \
            getattr(install_mod, "KNOWN_HOOKS", None)

    def test_install_hook_is_v2(self, install_mod):
        assert install_mod.HOOK.encode("utf-8") == _T156_V2

    def test_the_generated_gitignore_ignores_venv_gates(self, install_mod):
        """G4 第 5 步:install 產生的 `.gitignore` 永久含 `.venv-gates/`。"""
        assert ".venv-gates/" in install_mod.GITIGNORE_FRAMEWORK, install_mod.GITIGNORE_FRAMEWORK


class TestT156RT6InstalledRepoUsesTheLauncher:
    """RT6:乾淨 target 裝完之後,兩支 pre-commit 都是 HOOK v2(經啟動器)。"""

    def test_rt6_git_hooks_pre_commit_is_v2(self, g3_installed_repo):
        assert (g3_installed_repo / ".git" / "hooks" / "pre-commit").read_bytes() == _T156_V2

    def test_rt6_githooks_pre_commit_is_v2(self, g3_installed_repo):
        assert (g3_installed_repo / ".githooks" / "pre-commit").read_bytes() == _T156_V2


# ── RT8:`--rehook` ──────────────────────────────────────────────────────────

def _t156_rehook_target(tmp_path, git_hook=_T156_V1, githooks=_T156_V1, venv=True, installed=True):
    """已安裝的下游(最小形):gate.py + 允許清單 + 帳本 + CLAUDE.md,`.githooks/pre-commit` 已提交。"""
    t = tmp_path / "rt"
    t.mkdir()
    _t156_git(t, "init", "-q")
    _t156_git(t, "config", "user.email", "t@t")
    _t156_git(t, "config", "user.name", "t")
    files = {"CLAUDE.md": b"# project\n", "app.txt": b"app\n",
             ".dev/pipeline.json": b'{"current_stage": "idle"}\n',
             ".dev/test-runs.jsonl": b'{"r": 1}\n', ".dev/gate-exemptions.jsonl": b'{"e": 1}\n'}
    if installed:
        files[".claude/hooks/gate.py"] = b"# gate\n"
        files[".agents/extension-allowlist.json"] = b"{}\n"
    for rel, data in files.items():
        p = t / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    if githooks is not None:
        (t / ".githooks").mkdir()
        (t / ".githooks" / "pre-commit").write_bytes(githooks)
    _t156_git(t, "add", "-A")
    _t156_git(t, "commit", "-q", "-m", "installed")
    if venv:
        _t156_fake_venv(t)
        with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
            f.write(".venv-gates/\n")
    hooks = [t / ".git" / "hooks" / "pre-commit", t / ".githooks" / "pre-commit"]
    if git_hook is not None:
        hooks[0].parent.mkdir(parents=True, exist_ok=True)
        hooks[0].write_bytes(git_hook)
    for h in hooks:
        if h.exists():
            os.utime(str(h), ns=(_T156_T, _T156_T))
    return t


def _t156_hook_state(t):
    out = {}
    for rel in (".git/hooks/pre-commit", ".githooks/pre-commit"):
        p = t / rel
        if p.exists():
            st = os.stat(str(p))
            out[rel] = (p.read_bytes(), _t156_stat.S_IMODE(st.st_mode), st.st_mtime_ns)
        else:
            out[rel] = None
    return out


def _t156_rehook_mod():
    return _load("install_t156_rehook", "install.py")


class TestT156RT8Rehook:

    def _refused_and_unchanged(self, t):
        mod = _t156_rehook_mod()
        before = _t156_snapshot(t)
        with pytest.raises(SystemExit) as e:
            mod.rehook(str(t))
        assert e.value.code not in (0, None)
        assert _t156_snapshot(t) == before

    def test_rt8_a_no_venv_gates_is_refused(self, tmp_path):
        self._refused_and_unchanged(_t156_rehook_target(tmp_path, venv=False))

    def test_rt8_a_cli_rehook_mode_refuses_without_venv_gates(self, tmp_path):
        """`install.py --rehook <target>` 這個 CLI 模式存在,拒絕時說出缺的是 `.venv-gates`。"""
        t = _t156_rehook_target(tmp_path, venv=False)
        before = _t156_snapshot(t)
        p = _t156_subprocess.run([_t156_sys.executable, os.path.join(PORTABLE, "install.py"),
                                  "--rehook", str(t)], capture_output=True)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        assert p.returncode != 0, out
        assert ".venv-gates" in out, out
        assert _t156_snapshot(t) == before

    def test_rt8_b_never_installed_is_refused(self, tmp_path):
        self._refused_and_unchanged(_t156_rehook_target(tmp_path, installed=False))

    def test_rt8_c_unknown_hook_content_is_refused(self, tmp_path):
        custom = b"#!/bin/sh\nnpm run lint\n"
        self._refused_and_unchanged(_t156_rehook_target(tmp_path, git_hook=custom, githooks=custom))

    def test_rt8_d_only_the_two_hooks_change(self, tmp_path):
        """(d):除了兩支 pre-commit,所有受追蹤檔、`.dev/`、允許清單、CLAUDE.md、`.git/` 其餘部分逐位元組不變;
        兩支都變成 v2(LF)。"""
        t = _t156_rehook_target(tmp_path)
        mod = _t156_rehook_mod()
        before = _t156_snapshot(t)
        assert mod.rehook(str(t)) == "updated"
        after = _t156_snapshot(t)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        assert changed == [".git/hooks/pre-commit", ".githooks/pre-commit"], changed
        assert (t / ".git" / "hooks" / "pre-commit").read_bytes() == _T156_V2
        assert (t / ".githooks" / "pre-commit").read_bytes() == _T156_V2

    def test_rt8_e_already_v2_is_a_no_op(self, tmp_path):
        t = _t156_rehook_target(tmp_path, git_hook=_T156_V2, githooks=_T156_V2)
        mod = _t156_rehook_mod()
        before, hooks = _t156_snapshot(t), _t156_hook_state(t)
        assert mod.rehook(str(t)) == "no-op"
        assert _t156_snapshot(t) == before
        assert _t156_hook_state(t) == hooks

    def test_rt8_f_no_commit_is_created(self, tmp_path):
        t = _t156_rehook_target(tmp_path)
        head = _t156_git(t, "rev-parse", "HEAD").stdout
        count = _t156_git(t, "rev-list", "--all", "--count").stdout
        _t156_rehook_mod().rehook(str(t))
        assert _t156_git(t, "rev-parse", "HEAD").stdout == head
        assert _t156_git(t, "rev-list", "--all", "--count").stdout == count

    def test_rt8_g_one_hook_missing_is_refused(self, tmp_path):
        """沒有 `.githooks/`(舊下游的形狀)⇒ fail-closed,另一支也不寫。"""
        self._refused_and_unchanged(_t156_rehook_target(tmp_path, githooks=None))

    def test_rt8_h_one_known_one_custom_is_refused(self, tmp_path):
        self._refused_and_unchanged(
            _t156_rehook_target(tmp_path, git_hook=_T156_V1, githooks=b"#!/bin/sh\necho custom\n"))

    def test_rt8_i_a_failed_second_replacement_rolls_back(self, tmp_path, monkeypatch):
        """(i):第二支替換失敗 ⇒ 第一支回滾;兩支的內容、mode、mtime 都回原狀。"""
        t = _t156_rehook_target(tmp_path)
        mod = _t156_rehook_mod()
        real = mod._replace_hook
        calls = []

        def flaky(path, data):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("injected failure on the second replacement")
            return real(path, data)
        monkeypatch.setattr(mod, "_replace_hook", flaky)
        before, hooks = _t156_snapshot(t), _t156_hook_state(t)
        with pytest.raises((OSError, SystemExit)):
            mod.rehook(str(t))
        assert len(calls) == 2, calls
        assert _t156_hook_state(t) == hooks
        assert _t156_snapshot(t) == before

    @pytest.mark.parametrize("variant", ["crlf-v1-is-known", "trailing-space-is-unknown", "bom-is-unknown"])
    def test_rt8_j_only_crlf_is_normalised(self, tmp_path, variant):
        """(j)(G2):唯一允許的正規化是 CRLF→LF。行尾空白、BOM 一律「不認得」。"""
        if variant == "crlf-v1-is-known":
            crlf = _T156_V1.replace(b"\n", b"\r\n")
            t = _t156_rehook_target(tmp_path, git_hook=crlf, githooks=crlf)
            assert _t156_rehook_mod().rehook(str(t)) == "updated"
            assert (t / ".git" / "hooks" / "pre-commit").read_bytes() == _T156_V2
            assert (t / ".githooks" / "pre-commit").read_bytes() == _T156_V2
            return
        bad = (_T156_V1.replace(b"--pre-commit\n", b"--pre-commit \n")
               if variant == "trailing-space-is-unknown" else b"\xef\xbb\xbf" + _T156_V1)
        assert bad != _T156_V1
        self._refused_and_unchanged(_t156_rehook_target(tmp_path, git_hook=_T156_V1, githooks=bad))

    def test_rt8_k_crlf_v2_is_a_no_op(self, tmp_path):
        """(k)(F0c (a)):CRLF 版的 v2 經 CRLF→LF 等於 v2 ⇒ 已是最新 ⇒ no-op,內容與 mtime 都不變。"""
        crlf = _T156_V2.replace(b"\n", b"\r\n")
        t = _t156_rehook_target(tmp_path, git_hook=crlf, githooks=crlf)
        mod = _t156_rehook_mod()
        before, hooks = _t156_snapshot(t), _t156_hook_state(t)
        assert mod.rehook(str(t)) == "no-op"
        assert _t156_snapshot(t) == before
        assert _t156_hook_state(t) == hooks


# ── RT9 / RT10:install 的事前檢查(G4、D-10、F0c (b))─────────────────────────

class TestT156RT9RT10InstallPrecheck:

    def test_rt9_no_venv_gates_fails_before_the_first_write(self, tmp_path, monkeypatch):
        """RT9:乾淨、已 git init 的 target,沒有 `.venv-gates` ⇒ install 在第一次寫入之前失敗;
        工作區、index、`.git/hooks/` 全部不變(快照涵蓋 `.git/` 全部)。"""
        _t156_isolated_home(tmp_path, monkeypatch)
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t156_rt9", "install.py")
        before = _t156_snapshot(t)
        with pytest.raises(SystemExit) as e:
            mod.main(str(t))
        assert e.value.code not in (0, None)
        assert _t156_snapshot(t) == before

    def test_rt9_a_missing_target_directory_is_not_created(self, tmp_path, monkeypatch):
        """`install.py:625` 的 `os.makedirs(target)` 本身就是一次寫入 —— 事前檢查要排在它之前。"""
        _t156_isolated_home(tmp_path, monkeypatch)
        t = tmp_path / "does-not-exist"
        mod = _load("install_t156_rt9b", "install.py")
        with pytest.raises(SystemExit) as e:
            mod.main(str(t))
        assert e.value.code not in (0, None)
        assert not t.exists()

    @pytest.mark.parametrize("installer_python", ["as-is", "pretend-upstream-venv"])
    def test_rt10_an_invalid_identity_fails_before_the_first_write(self, tmp_path, monkeypatch,
                                                                    installer_python):
        """RT10:`.venv-gates` 存在但身分不合法 ⇒ 在第一次寫入之前失敗。
        驗證用的直譯器必須是 `<target>/.venv-gates` 那一支,執行**上游**的 `runtime_identity.py`,
        帶 `--repo <target> --profile downstream`;不是 install 自己的 `sys.executable` ——
        install 本身在合法的上游 `.venv-gates` 裡執行時,結果也必須相同(F0c (b))。"""
        _t156_isolated_home(tmp_path, monkeypatch)
        t = _t156_clean_git_target(tmp_path)
        _t156_fake_venv(t)
        with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
            f.write(".venv-gates/\n")
        if installer_python == "pretend-upstream-venv":
            fake_up = os.path.join(str(tmp_path), "upstream", ".venv-gates", "Scripts", "python.exe")
            monkeypatch.setattr(_t156_sys, "executable", fake_up)
        mod = _load("install_t156_rt10_" + installer_python.replace("-", "_"), "install.py")
        real_run = _t156_subprocess.run
        identity_calls = []

        def spy(args, *a, **kw):
            if any("runtime_identity.py" in str(x) for x in args):
                identity_calls.append([str(x) for x in args])
                return _t156_subprocess.CompletedProcess(args, 1, b"", b"identity: profile mismatch")
            return real_run(args, *a, **kw)
        monkeypatch.setattr(mod.subprocess, "run", spy)
        before = _t156_snapshot(t)
        with pytest.raises(SystemExit) as e:
            mod.main(str(t))
        assert e.value.code not in (0, None)
        assert identity_calls, "install 沒有執行身分檢查就往下走了"
        argv = identity_calls[0]
        assert os.path.normcase(os.path.abspath(argv[0])) in _t156_venv_pythons(t), argv
        assert argv[0] != _t156_sys.executable and argv[0] != "python", argv
        want_ri = os.path.normcase(os.path.realpath(os.path.join(mod.SRC_ROOT, ".claude", "portable",
                                                                 "runtime_identity.py")))
        assert os.path.normcase(os.path.realpath(argv[1])) == want_ri, argv
        i, j = argv.index("--repo"), argv.index("--profile")
        assert os.path.normcase(os.path.realpath(argv[i + 1])) == os.path.normcase(os.path.realpath(str(t)))
        assert argv[j + 1] == "downstream", argv
        assert _t156_snapshot(t) == before


# ══════════════════════════════════════════════════════════════════════════
# 刪規則輪 —— 安裝後自我檢查改以 R4 空提交探針證明閘門仍會擋
# ══════════════════════════════════════════════════════════════════════════
#
# R2 降為提示之後,舊探針(前置站提交原始碼、要求 [R2 擋下)必然失敗。
# 新探針在**被安裝的 repo 內**刪一個鏡像 SKILL.md,`git commit --allow-empty`,
# 要求 R4 擋下且指向那個檔,再以 `build_mirrors` 重建(探針位置裁決整理 v2)。
#
# 本段用**假 git**(替換 `run`)驗探針自己的判定與前提;
# 「真 git + 真 hook + 空提交會觸發 R4」的證據是完整安裝 fixture(v2 第 8 點),不是這裡。

_RP_HEAD_A = "a" * 40
_RP_HEAD_B = "b" * 40
_RP_SKILL = "alpha"
_RP_MIRROR_REL = ".claude/skills/%s/SKILL.md" % _RP_SKILL
_RP_R4_BODY = u"鏡像缺少 %s —— 正典有而鏡像沒有。" % _RP_MIRROR_REL


def _rp_block(*entries, **kw):
    """照 `gate.py` 的 `mode_pre_commit` 擋下段的版面組出假輸出:
    (可選的)提示段 → `commit 已擋下,N 項違規:` → 每項兩格縮排 → 結尾說明。"""
    head = kw.get("advisory", u"")
    return (head + u"\n[六站閘門/pre-commit] commit 已擋下,%d 項違規:\n\n" % len(entries)
            + u"".join(u"  %s\n" % e for e in entries)
            + u"\n上面每一項都指出了是哪一個前提沒滿足 —— 修掉它們再提交。\n")


_RP_R4_ENTRY = u"[R4][enforce] " + _RP_R4_BODY
_RP_R10_WRAP = u"[R10][enforce] [R4] %s（共 1 筆）" % _RP_R4_BODY


def _rp_target(tmp_path):
    t = tmp_path / "t"
    body = b"# alpha\n"
    for d in (".agents/skills", ".claude/skills", "skills"):
        p = t.joinpath(*d.split("/")) / _RP_SKILL
        p.mkdir(parents=True)
        (p / "SKILL.md").write_bytes(body)
    (t / ".dev").mkdir()
    (t / ".dev" / "pipeline.json").write_bytes(b'{"current_stage": "idle"}\n')
    return t


class _RPGate(object):
    def __init__(self, baseline=()):
        self.baseline = list(baseline)

    def check_skill_copies(self):
        return list(self.baseline)


class _RPGit(object):
    """假 git:只回答探針會問的那幾個問題,其餘一律記下並視為未知指令。"""

    def __init__(self, target, commit_rc=1, commit_out=None, staged="",
                 on_commit=None):
        self.target = target
        self.calls = []
        self.head = _RP_HEAD_A
        self.index = "100644 0000 0\tREADME\n"
        self.status = ""
        self.staged = staged
        self.commit_rc = commit_rc
        self.commit_out = commit_out if commit_out is not None else _rp_block(_RP_R4_ENTRY)
        self.on_commit = on_commit

    def __call__(self, args, cwd, check=True):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["git", "rev-parse"]:
            return 0, self.head + "\n"
        if args[:3] == ["git", "diff", "--cached"]:
            return 0, self.staged
        if args[:2] == ["git", "ls-files"]:
            return 0, self.index
        if args[:2] == ["git", "status"]:
            return 0, self.status
        if args[:2] == ["git", "commit"]:
            if self.on_commit:
                self.on_commit(self)
            return self.commit_rc, self.commit_out
        raise AssertionError(u"探針發出了未預期的指令:%r" % (args,))


def _rp_probe(tmp_path, monkeypatch, tag, gate=None, **git_kw):
    mod = _load("install_rp_" + tag, "install.py")
    t = _rp_target(tmp_path)
    fake = _RPGit(t, **git_kw)
    monkeypatch.setattr(mod, "run", fake)
    return mod, t, fake, (gate if gate is not None else _RPGate())


def _rp_never(args_list, verb):
    return not [a for a in args_list if len(a) > 1 and a[0] == "git" and a[1] == verb]


class TestRulePruningInstallProbe:

    def test_blocked_by_r4_naming_the_deleted_mirror_passes(self, tmp_path, monkeypatch):
        """擋下且 R4 指向本次刪除的鏡像檔 ⇒ 通過;鏡像重建回原內容;
        空提交、不 add 任何路徑、不寫 `.dev/pipeline.json`、不 reset。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "ok")
        pipeline_before = (t / ".dev" / "pipeline.json").read_bytes()
        out = mod._probe_r4(str(t), gate)
        assert "[R4" in out and _RP_MIRROR_REL in out
        commits = [a for a in git.calls if a[:2] == ["git", "commit"]]
        assert len(commits) == 1 and "--allow-empty" in commits[0], git.calls
        assert _rp_never(git.calls, "add") and _rp_never(git.calls, "reset"), git.calls
        assert (t / ".dev" / "pipeline.json").read_bytes() == pipeline_before
        assert (t / ".claude" / "skills" / _RP_SKILL / "SKILL.md").read_bytes() == b"# alpha\n"

    def test_the_mirror_is_absent_while_the_commit_runs(self, tmp_path, monkeypatch):
        """探針真的刪了那個鏡像檔才提交 —— 否則 R4 的訊息是別處來的。"""
        seen = []
        mirror = None

        def look(git):
            seen.append(os.path.exists(str(mirror)))
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "absent", on_commit=look)
        mirror = t / ".claude" / "skills" / _RP_SKILL / "SKILL.md"
        mod._probe_r4(str(t), gate)
        assert seen == [False]

    def test_let_through_fails_and_reports_both_heads(self, tmp_path, monkeypatch):
        """放行(rc=0)⇒ SystemExit,訊息含前後 HEAD 完整雜湊;不 reset。"""
        def lands(git):
            git.head = _RP_HEAD_B
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "through",
                                      commit_rc=0, commit_out=u"[master bbbbbbb] probe\n",
                                      on_commit=lands)
        with pytest.raises(SystemExit) as e:
            mod._probe_r4(str(t), gate)
        msg = str(e.value.code)
        assert _RP_HEAD_A in msg and _RP_HEAD_B in msg, msg
        assert _rp_never(git.calls, "reset"), git.calls

    @pytest.mark.parametrize("out", [
        u"error: cannot spawn .git/hooks/pre-commit: No such file or directory\n",
        _rp_block(u"[R10/fail-closed] claude_root_invalid"),
        _rp_block(u"[R4][enforce] 鏡像缺少 skills/%s/SKILL.md —— 正典有而鏡像沒有。" % _RP_SKILL),
        # 區塊外(例如提示段)的 R4 字樣不算擋下
        u"[六站閘門/指引] …\n  [R4] %s\n" % _RP_R4_BODY,
    ], ids=["environment-error", "other-rule", "r4-names-another-file", "r4-outside-the-block"])
    def test_nonzero_without_r4_on_the_deleted_mirror_fails(self, tmp_path, monkeypatch, out):
        """rc≠0 但沒有 [R4、或 R4 沒指向本次刪除的檔 ⇒ SystemExit(不得當成成功阻擋)。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "nor4", commit_rc=1, commit_out=out)
        with pytest.raises(SystemExit):
            mod._probe_r4(str(t), gate)

    @pytest.mark.parametrize("what", ["head", "index", "fingerprint"])
    def test_any_change_across_the_probe_fails_without_reset(self, tmp_path, monkeypatch, what):
        """前後 HEAD、index 或受影響內容指紋不同 ⇒ SystemExit,且沒有發出任何 reset。"""
        def drift(git):
            if what == "head":
                git.head = _RP_HEAD_B
            elif what == "index":
                git.index += "100644 1111 0\tother\n"
            else:
                (git.target / ".dev" / "pipeline.json").write_bytes(b'{"current_stage": "spec"}\n')
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "drift_" + what, on_commit=drift)
        with pytest.raises(SystemExit) as e:
            mod._probe_r4(str(t), gate)
        assert _RP_HEAD_A in str(e.value.code)
        assert _rp_never(git.calls, "reset"), git.calls

    def test_staged_content_means_the_probe_does_not_run(self, tmp_path, monkeypatch):
        """原本有暫存內容 ⇒ 不執行探針(不刪鏡像、不提交),工作內容不變。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "staged", staged="pkg/x.py\n")
        rebuilt = []
        monkeypatch.setattr(mod, "build_mirrors", lambda target: rebuilt.append(target) or [])
        with pytest.raises(SystemExit):
            mod._probe_r4(str(t), gate)
        assert _rp_never(git.calls, "commit") and _rp_never(git.calls, "reset"), git.calls
        assert _rp_never(git.calls, "restore") and _rp_never(git.calls, "stash"), git.calls
        assert (t / ".claude" / "skills" / _RP_SKILL / "SKILL.md").exists()
        assert rebuilt == []

    @pytest.mark.parametrize("why", ["mirror-modified", "r4-baseline-red"])
    def test_a_failed_mirror_precondition_stops_before_deleting(self, tmp_path, monkeypatch, why):
        """鏡像有既存修改,或 R4 基準不通過 ⇒ 停下,未刪檔、未重建、未提交。"""
        gate = _RPGate(baseline=["[R4] 鏡像缺少 skills/beta"] if why == "r4-baseline-red" else ())
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "pre_" + why.replace("-", "_"), gate=gate)
        mirror = t / ".claude" / "skills" / _RP_SKILL / "SKILL.md"
        if why == "mirror-modified":
            mirror.write_bytes(b"# alpha (user edit)\n")
        before = mirror.read_bytes()
        rebuilt = []
        monkeypatch.setattr(mod, "build_mirrors", lambda target: rebuilt.append(target) or [])
        with pytest.raises(SystemExit):
            mod._probe_r4(str(t), gate)
        assert mirror.read_bytes() == before
        assert rebuilt == []
        assert _rp_never(git.calls, "commit"), git.calls

    def test_a_failed_rebuild_is_reported(self, tmp_path, monkeypatch):
        """重建失敗 ⇒ SystemExit,訊息明說重建失敗與哪個檔沒回來。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "rebuild")

        def boom(target):
            raise OSError("disk full")
        monkeypatch.setattr(mod, "build_mirrors", boom)
        with pytest.raises(SystemExit) as e:
            mod._probe_r4(str(t), gate)
        msg = str(e.value.code)
        assert u"重建" in msg and _RP_MIRROR_REL in msg and "disk full" in msg, msg
        assert _rp_never(git.calls, "reset"), git.calls

    def test_verify_no_longer_touches_the_stage_card_or_adds_a_probe_file(self):
        """`verify()` 的探針段不再改站牌、不再建 `probe_gate_is_alive.py`(讀碼層級的反控)。"""
        import inspect
        mod = _load("install_rp_src", "install.py")
        src = inspect.getsource(mod.verify)
        assert "probe_gate_is_alive" not in src and '"current_stage"' not in src, src
        assert "_probe_r4(" in src, src

    @pytest.mark.parametrize("entries,advisory", [
        ((_RP_R4_ENTRY,), u""),
        ((_RP_R10_WRAP, _RP_R4_ENTRY), u""),
        ((_RP_R4_ENTRY,), u"[六站閘門/指引] 以下是流程規則的判定 —— 已降為工作指引,本次不擋:\n"
                          u"  [R6] not/in/the/tree.py 不在機制上線 commit 的樹裡\n"),
    ], ids=["r4-only", "r4-plus-r10-wrapping-the-same-r4", "r4-plus-advisories"])
    def test_the_allowed_hard_blocks_pass(self, tmp_path, monkeypatch, entries, advisory):
        """收緊後的判定(續做三第 5 點):硬擋只有 R4(指向本次刪除的檔),
        或另加一則**包著同一則 R4 違規**的 R10 ⇒ 通過。提示段不是硬擋,不影響。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "allowed",
                                      commit_out=_rp_block(*entries, advisory=advisory))
        mod._probe_r4(str(t), gate)

    @pytest.mark.parametrize("extra", [
        u"[R3][enforce] pkg/x.py 沒有對應的測試檔",
        u"[R10/fail-closed] synced_unmanaged：未受管入口",
        u"[R10][enforce] [R4] 鏡像內容與正典不一致:%s(共 1 筆)" % _RP_MIRROR_REL,
        u"[R10][enforce] %s" % _RP_MIRROR_REL,
    ], ids=["r4-plus-another-rule", "r4-plus-r10-fail-closed",
            "r10-same-file-different-reason", "r10-only-names-the-file"])
    def test_any_other_hard_block_fails(self, tmp_path, monkeypatch, extra):
        """R4 + 其他任何硬擋 ⇒ SystemExit;R10 只同檔名而違規原因不同,也算其他硬擋。"""
        mod, t, git, gate = _rp_probe(tmp_path, monkeypatch, "other",
                                      commit_out=_rp_block(_RP_R4_ENTRY, extra))
        with pytest.raises(SystemExit) as e:
            mod._probe_r4(str(t), gate)
        assert extra.split()[0] in str(e.value.code), e.value.code

    def test_the_report_title_names_the_r4_probe(self):
        """`main()` 印的標題只改字:不再說「R2 在 idle 站擋下」。"""
        import inspect
        mod = _load("install_rp_title", "install.py")
        src = inspect.getsource(mod.main)
        assert u"閘門實測（R4 空提交探針）" in src, src
        assert u"R2 在 idle 站" not in src, src


# ══════════════════════════════════════════════════════════════════════════
# 票 169 輪一紅燈 —— 新下游安裝的 extension 名冊前置核准(L1-2 裁 (a))
# ══════════════════════════════════════════════════════════════════════════
#
# 本段釘住的介面(票 169〈五之一〉;實作站照此實作):
#   install.main(target, approve_inventory=None)
#   install.inventory_candidate(target, claude_root=..., upstream_head=...) -> (canonical_bytes, hash)
#   install.CANDIDATES_DIR      候選檔根目錄(模組屬性,呼叫時才讀;本段一律換成 tmp)
#   install.EXIT_INVENTORY_PENDING  未核准停止的結束碼(非 0 int)
#   CLI:install.py <target> [--approve-inventory <64 碼 hex>];不得有任何自動核准旗標
#
# 隔離:家目錄一律指到 tmp(`_t169_home`),候選檔根目錄一律換成 tmp,
# 不讀寫真實使用者層,不寫上游的 `.dev/`。
# 紅燈類 = 前 6 條;baseline regression 類 = test_candidate_no_auto_approve_option。

import json as _t169_json
import shutil as _t169_shutil

_T169_SKILL_REL = ("skills", "synced", "t169bucket", "SKILL.md")


def _t169_sha(data):
    return _t156_hashlib.sha256(data).hexdigest()


def _t169_home(tmp_path, monkeypatch):
    """隔離家目錄 `<tmp>/t169-home/.claude`:一個 synced bucket(SKILL.md + marker)與一個自訂 command。"""
    home = tmp_path / "t169-home"
    claude = home / ".claude"
    base = claude / "skills" / "synced"
    (base / "t169bucket").mkdir(parents=True)
    (base / "t169bucket" / "SKILL.md").write_bytes(b"# t169 synced skill\n")
    (base / ".bucket-t169bucket").write_bytes(b"t169bucket\n")
    (claude / "commands").mkdir()
    (claude / "commands" / "t169cmd.md").write_bytes(b"# t169 custom command\n")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(_t156_sys, "path", list(_t156_sys.path))
    if "gate" in _t156_sys.modules:
        monkeypatch.setitem(_t156_sys.modules, "gate", _t156_sys.modules["gate"])
    assert os.path.expanduser("~") == str(home), "家目錄沒有隔離 —— 拒絕往下"
    return claude


def _t169_target(tmp_path, name="target", real_venv=False):
    """乾淨、已有一個 commit 的 target;`.venv-gates/` 已登記在 exclude(否則 refuse_if_dirty 會擋)。"""
    t = _t156_clean_git_target(tmp_path, name)
    with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
        f.write(".venv-gates/\n")
    if real_venv:
        import venv
        venv.EnvBuilder(system_site_packages=True, with_pip=False).create(str(t / ".venv-gates"))
    else:
        _t156_fake_venv(t)
    return t


def _t169_mod(tmp_path, monkeypatch, tag):
    mod = _load("install_t169_" + tag, "install.py")
    cands = tmp_path / "t169-candidates"
    monkeypatch.setattr(mod, "CANDIDATES_DIR", str(cands), raising=False)
    monkeypatch.setattr(mod, "_run_target_identity", lambda *a, **k: (True, "t169 stub"))
    return mod, cands


def _t169_run(mod, target, capsys, **kw):
    """跑 `main`,預期 SystemExit。回 (結束碼, 全部輸出 + 結束訊息)。"""
    capsys.readouterr()
    with pytest.raises(SystemExit) as e:
        mod.main(str(target), **kw)
    cap = capsys.readouterr()
    return e.value.code, cap.out + cap.err + "\n" + str(e.value.code)


def _t169_candidates(cands):
    """`<CANDIDATES_DIR>/<target-id>/<hash>.json` 全部候選檔(排序後的 Path 串列)。"""
    out = []
    if cands.is_dir():
        for d in sorted(cands.iterdir()):
            if d.is_dir():
                out.extend(sorted(p for p in d.iterdir() if p.name.endswith(".json")))
    return out


def _t169_only_candidate(cands):
    files = _t169_candidates(cands)
    assert len(files) == 1, files
    return files[0], files[0].name[:-len(".json")]


class TestTicket169InstallCandidate:

    def test_candidate_without_approval_stops_before_any_write(self, tmp_path, monkeypatch, capsys):
        """不帶旗標 ⇒ 結束碼 EXIT_INVENTORY_PENDING(非 0);target 全部檔案(含 `.git/` 的 HEAD、index、config)
        與開始前相同;候選檔存在,檔名 = 其 bytes 的 SHA-256 = 輸出印出的 hash。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "pending")
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys)
        assert code not in (0, None), out
        assert code == getattr(mod, "EXIT_INVENTORY_PENDING", u"<install 未定義 EXIT_INVENTORY_PENDING>"), out
        assert _t156_snapshot(t) == before, "target 在核准前被寫入"
        f, h = _t169_only_candidate(cands)
        assert _t169_sha(f.read_bytes()) == h
        assert h in out, out

    def test_candidate_hash_binds_head_target_and_content(self, tmp_path, monkeypatch):
        """同一狀態重算兩次 ⇒ 相同;只改 agent-gates HEAD / target 路徑 / target HEAD / synced 內容 ⇒ hash 各不相同。"""
        claude = _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, _cands = _t169_mod(tmp_path, monkeypatch, "binds")
        cand = getattr(mod, "inventory_candidate", None)
        assert cand is not None, "install 沒有 inventory_candidate"
        up = "1" * 40
        b1, h1 = cand(str(t), claude_root=str(claude), upstream_head=up)
        b2, h2 = cand(str(t), claude_root=str(claude), upstream_head=up)
        assert (b1, h1) == (b2, h2)
        assert _t169_sha(b1) == h1
        doc = _t169_json.loads(b1.decode("utf-8"))
        assert doc["agent_gates_head"] == up, doc
        seen = {"base": h1}
        seen["upstream_head"] = cand(str(t), claude_root=str(claude), upstream_head="2" * 40)[1]
        moved = tmp_path / "target-moved"
        _t169_shutil.copytree(str(t), str(moved))
        seen["target_path"] = cand(str(moved), claude_root=str(claude), upstream_head=up)[1]
        (t / "app.txt").write_text("app v2\n", encoding="utf-8")
        _t156_git(t, "add", "app.txt")
        _t156_git(t, "commit", "-q", "-m", "second")
        seen["target_head"] = cand(str(t), claude_root=str(claude), upstream_head=up)[1]
        claude.joinpath(*_T169_SKILL_REL).write_bytes(b"# t169 synced skill v2\n")
        seen["synced_content"] = cand(str(t), claude_root=str(claude), upstream_head=up)[1]
        assert len(set(seen.values())) == len(seen), seen

    def test_candidate_approved_hash_proceeds(self, tmp_path, monkeypatch, capsys):
        """帶正確 hash ⇒ 安裝跑完;目標名冊非空且等於候選的 inventory;verify 不再判 synced 額外或 user-commands 未登記。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path, real_venv=True)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "approved")
        _code, _out = _t169_run(mod, t, capsys)
        f, h = _t169_only_candidate(cands)
        doc = _t169_json.loads(f.read_bytes().decode("utf-8"))
        capsys.readouterr()
        mod.main(str(t), approve_inventory=h)
        cap = capsys.readouterr()
        out = cap.out + cap.err
        with open(str(t / ".agents" / "extension-inventory.json"), encoding="utf-8") as fh:
            inv = _t169_json.load(fh)
        assert inv["entries"], inv
        assert inv == doc["inventory"], (inv, doc["inventory"])
        assert u"未受管入口：synced" not in out and u"user-commands 未登記" not in out, out
        assert u"閘門實測（R4 空提交探針）" in out, out

    def test_candidate_stale_approval_zero_write(self, tmp_path, monkeypatch, capsys):
        """取得 hash 後改一個 synced 檔,再帶舊 hash ⇒ 停止;target 不變;寫出新候選(新 hash 有印出);舊候選仍在。"""
        claude = _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "stale")
        _t169_run(mod, t, capsys)
        f1, h1 = _t169_only_candidate(cands)
        old = f1.read_bytes()
        claude.joinpath(*_T169_SKILL_REL).write_bytes(b"# t169 synced skill changed\n")
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys, approve_inventory=h1)
        assert code not in (0, None), out
        assert _t156_snapshot(t) == before, "過期核准仍寫入了 target"
        assert f1.is_file() and f1.read_bytes() == old, "舊候選被動過"
        new = [p for p in _t169_candidates(cands) if p.name != f1.name]
        assert len(new) == 1, new
        h2 = new[0].name[:-len(".json")]
        assert h2 != h1 and _t169_sha(new[0].read_bytes()) == h2
        assert h2 in out, out

    def test_candidate_hash_from_other_target_rejected(self, tmp_path, monkeypatch, capsys):
        """A repo 的 hash 用在 B repo ⇒ 停止,B 零寫入。"""
        _t169_home(tmp_path, monkeypatch)
        a = _t169_target(tmp_path, "repo-a")
        b = _t169_target(tmp_path, "repo-b")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "other")
        _t169_run(mod, a, capsys)
        _fa, ha = _t169_only_candidate(cands)
        before = _t156_snapshot(b)
        code, out = _t169_run(mod, b, capsys, approve_inventory=ha)
        assert code not in (0, None), out
        assert _t156_snapshot(b) == before, "別的 target 的核准寫入了 B"

    def test_candidate_recomputes_and_rejects_corrupt_existing_file(self, tmp_path, monkeypatch, capsys):
        """產生候選 H → 竄改 <H>.json → 帶 H 重跑 ⇒ 依現況重算仍得 H,但既有檔 hash 不符 ⇒ 停止;
        target 不變;<H>.json 未被覆寫(仍是竄改後的 bytes);輸出標示候選證據毀損。"""
        claude = _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "corrupt")
        _t169_run(mod, t, capsys)
        f, h = _t169_only_candidate(cands)
        orig = f.read_bytes()
        up = _t169_json.loads(orig.decode("utf-8"))["agent_gates_head"]
        tampered = orig + b"\n{\"t169\": \"tampered\"}\n"
        f.write_bytes(tampered)
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys, approve_inventory=h)
        assert code not in (0, None), out
        assert _t156_snapshot(t) == before, "候選證據毀損時仍寫入了 target"
        assert f.read_bytes() == tampered, "毀損的候選檔被覆寫"
        assert (u"候選證據毀損" in out) or ("candidate evidence corruption" in out.lower()), out
        assert h in out, out
        assert mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head=up)[1] == h

    @pytest.mark.parametrize("argv", [
        ["--approve-latest", "{t}"],
        ["{t}", "--approve-latest"],
        ["--auto-approve", "{t}"],
        ["{t}", "--approve-inventory", "latest"],
        ["{t}", "--approve-inventory"],
    ], ids=["approve-latest-first", "approve-latest-last", "auto-approve", "approve-inventory-latest",
            "approve-inventory-no-value"])
    def test_candidate_no_auto_approve_option(self, tmp_path, monkeypatch, argv):
        """baseline regression:CLI 不接受任何自動核准類旗標,在參數層就拒絕(不走到事前檢查),target 不被建立。"""
        _t169_home(tmp_path, monkeypatch)
        t = tmp_path / "never-created"
        script = os.path.join(PORTABLE, "install.py")
        args = [a.replace("{t}", str(t)) for a in argv]
        p = _t156_subprocess.run([_t156_sys.executable, script] + args, capture_output=True,
                                 env=dict(os.environ), timeout=120)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        assert p.returncode != 0, out
        assert u"[安裝/事前檢查]" not in out, out
        assert not t.exists()


# ── 票 169 輪二紅燈:空 repo(UNBORN)與非 git 目錄(裁決者 2026-11-04)──────────────
# 隔離同上:家目錄 `_t169_home`、候選檔根目錄 `_t169_mod`(CANDIDATES_DIR 換成 tmp)。

def _t169_unborn_target(tmp_path, name="unborn"):
    """`git init` 之後尚無任何 commit 的 target(unborn branch);`.venv-gates/` 已登記在 exclude。"""
    t = tmp_path / name
    t.mkdir()
    _t156_git(t, "init", "-q")
    _t156_git(t, "config", "user.email", "t@t")
    _t156_git(t, "config", "user.name", "t")
    with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
        f.write(".venv-gates/\n")
    _t156_fake_venv(t)
    return t


class TestTicket169UnbornAndNonRepo:

    def test_candidate_unborn_target_head_sentinel(self, tmp_path, monkeypatch, capsys):
        """unborn target ⇒ 停止、零寫入,候選 target.head 恰為 "UNBORN";建第一個 commit 後再跑 ⇒
        target.head 為 40 碼 SHA、新 hash ≠ 舊 hash;帶舊 hash ⇒ 停止、零寫入。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_unborn_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "unborn")
        pending = getattr(mod, "EXIT_INVENTORY_PENDING", u"<install 未定義 EXIT_INVENTORY_PENDING>")
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys)
        assert code == pending, out
        assert _t156_snapshot(t) == before, "unborn target 在核准前被寫入"
        f1, h1 = _t169_only_candidate(cands)
        doc1 = _t169_json.loads(f1.read_bytes().decode("utf-8"))
        assert doc1["target"]["head"] == "UNBORN", doc1["target"]
        (t / "app.txt").write_text("app\n", encoding="utf-8")
        _t156_git(t, "add", "app.txt")
        _t156_git(t, "commit", "-q", "-m", "first")
        sha = _t156_git(t, "rev-parse", "HEAD").stdout.decode("ascii").strip()
        code2, out2 = _t169_run(mod, t, capsys)
        assert code2 == pending, out2
        new = [p for p in _t169_candidates(cands) if p.name != f1.name]
        assert len(new) == 1, new
        h2 = new[0].name[:-len(".json")]
        doc2 = _t169_json.loads(new[0].read_bytes().decode("utf-8"))
        assert doc2["target"]["head"] == sha and len(sha) == 40, (doc2["target"], sha)
        assert h2 != h1
        before2 = _t156_snapshot(t)
        code3, out3 = _t169_run(mod, t, capsys, approve_inventory=h1)
        assert code3 not in (0, None), out3
        assert _t156_snapshot(t) == before2, "過期的 UNBORN 核准仍寫入了 target"

    def test_candidate_non_repo_target_stops(self, tmp_path, monkeypatch, capsys):
        """不是 git repo 的目錄 ⇒ 停止、內容與開始前相同(不得被 git init)、訊息指示先 git init、不產生候選。"""
        _t169_home(tmp_path, monkeypatch)
        t = tmp_path / "plain"
        t.mkdir()
        (t / "keep.txt").write_text("keep\n", encoding="utf-8")
        _t156_fake_venv(t)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "nonrepo")
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys)
        assert code not in (0, None), out
        assert _t156_snapshot(t) == before, "非 git 目錄被寫入"
        assert not (t / ".git").exists(), "installer 自行 git init 了目標"
        assert "git init" in out, out
        assert _t169_candidates(cands) == [], "非 git 目錄不應產生候選"


# ── 票 169 輪三紅燈:D4 沙盒例外(裁決者 2026-11-04,E1～E5)────────────────────────
# 本段釘住的內部介面(只有函式呼叫,沒有 CLI / 環境變數 / 設定檔入口):
#   install.create_disposable_repo(path, candidates_dir) -> 沙盒物件(親手 mkdir path;登記在同一程序的記憶體內)
#   install.install_disposable(sandbox)   只接受上面那個物件本身;其他一律拒絕、零寫入
#   install._registered_sandbox(obj)      判定函式(只看記憶體登記,不讀磁碟、不讀環境)
# 實作前的基準(輪三 Grep 實量,出現次數):install.py 的 os.environ / getenv 0 次;verify_gates.py 6 次。

import inspect as _t169_inspect
import re as _t169_re

_T169_ENV_RE = _t169_re.compile(r"os\.environ|getenv")
_T169_ENV_BASELINE = {"install.py": 0, "verify_gates.py": 6}


def _t169_src(name):
    with open(os.path.join(PORTABLE, name), encoding="utf-8") as f:
        return f.read()


class TestTicket169DisposableException:

    def test_candidate_disposable_self_approve_completes(self, tmp_path, monkeypatch, capsys):
        """沙盒建立函式親手建立的 tmp repo ⇒ 內部兩段式(產生候選 → 取 hash → 交回)完成安裝;
        候選檔只出現在沙盒的候選根目錄,不出現在 CANDIDATES_DIR。"""
        _t169_home(tmp_path, monkeypatch)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "disposable_ok")
        sb_cands = tmp_path / "sb-candidates"
        sandbox = mod.create_disposable_repo(str(tmp_path / "sb-repo"), str(sb_cands))
        repo = tmp_path / "sb-repo"
        assert repo.is_dir()
        _g3_bootstrap_like_setup(repo)
        mod.install_disposable(sandbox)
        out = capsys.readouterr().out
        f, _h = _t169_only_candidate(sb_cands)
        doc = _t169_json.loads(f.read_bytes().decode("utf-8"))
        with open(str(repo / ".agents" / "extension-inventory.json"), encoding="utf-8") as fh:
            inv = _t169_json.load(fh)
        assert inv["entries"] and inv == doc["inventory"], inv
        assert _t169_candidates(cands) == [], "候選檔寫到了沙盒以外的候選根目錄"
        assert u"閘門實測（R4 空提交探針）" in out, out

    def test_candidate_disposable_rejects_foreign_target(self, tmp_path, monkeypatch):
        """不是沙盒物件親手建立的 tmp repo(路徑同樣在 tmp 下)⇒ 拒絕 self-approve、該 repo 零寫入、不產生候選。"""
        _t169_home(tmp_path, monkeypatch)
        foreign = _t169_target(tmp_path, "foreign")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "disposable_foreign")
        before = _t156_snapshot(foreign)
        with pytest.raises(SystemExit) as e:
            mod.install_disposable(str(foreign))
        assert e.value.code not in (0, None)
        assert _t156_snapshot(foreign) == before, "外來 repo 被寫入"
        assert _t169_candidates(cands) == []

    @pytest.mark.parametrize("how", ["plain-string", "constructed-object", "retargeted-copy"])
    def test_candidate_disposable_rejects_forged_sandbox(self, tmp_path, monkeypatch, how):
        """以字串路徑、直接建構的物件、或複製真沙盒屬性後改指外來路徑的物件冒充沙盒 ⇒ 拒絕、零寫入。"""
        _t169_home(tmp_path, monkeypatch)
        foreign = _t169_target(tmp_path, "foreign")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "disposable_forged_" + how.replace("-", "_"))
        sb_cands = tmp_path / "sb-candidates"
        real = mod.create_disposable_repo(str(tmp_path / "sb-real"), str(sb_cands))
        if how == "plain-string":
            forged = str(foreign)
        elif how == "constructed-object":
            forged = type(real)(str(foreign))
        else:
            forged = type(real)(str(foreign))
            for k, v in getattr(real, "__dict__", {}).items():
                try:
                    setattr(forged, k, v)
                except AttributeError:
                    pass
        before = _t156_snapshot(foreign)
        with pytest.raises(SystemExit) as e:
            mod.install_disposable(forged)
        assert e.value.code not in (0, None)
        assert _t156_snapshot(foreign) == before, "冒充的沙盒寫入了外來 repo"
        assert _t169_candidates(cands) == [] and _t169_candidates(sb_cands) == []

    def test_candidate_disposable_no_external_entry(self):
        """CLI 選項集合 = 實作前({--rehook})+ --approve-inventory;兩支檔讀環境變數的次數不變;
        main 的參數只有 target 與 approve_inventory;判定函式不讀磁碟、環境、設定檔。"""
        src = _t169_src("install.py")
        block = src.split('if __name__ == "__main__":', 1)[1]
        flags = set(_t169_re.findall(r'"(--[a-z][a-z-]*)"', block))
        assert flags == {"--rehook", "--approve-inventory"}, flags
        for word in ("disposable", "self_approve", "self-approve", "sandbox"):
            assert word not in block.lower(), word
        for name, want in _T169_ENV_BASELINE.items():
            got = len(_T169_ENV_RE.findall(_t169_src(name)))
            assert got == want, (name, got, want)
        mod = _load("install_t169_entry", "install.py")
        assert list(_t169_inspect.signature(mod.main).parameters) == ["target", "approve_inventory"]
        judge = _t169_inspect.getsource(getattr(mod, "_registered_sandbox"))
        for bad in ("open(", "exists(", "isfile(", "listdir(", "environ", "getenv", "json", "argv"):
            assert bad not in judge, bad


# ── 票 169 輪四紅燈:第一個 commit 前重驗與自動復原(裁決者 2026-11-04,新裁決 3／4)──────────
# 本段釘住的介面(只有內部函式,沒有 CLI / 環境變數 / 設定檔入口):
#   install.EXIT_REVERIFY_ROLLED_BACK  重驗不一致、已復原(與 3/4/5 不同)
#   install.EXIT_ROLLBACK_FAILED       復原失敗或復原後驗證不一致(hard fail)
#   install._rollback(journal)         復原的唯一入口(spy 對象)
#   install._rb_remove(path)           復原時刪除一個本次新建的路徑
#   install._rb_restore(path, data, mode) / install._rb_restore_dir(path)  復原時還原開始前的檔 / 目錄
# 「核准後內容改變」一律包住 installer 內部已寫入的一步(build_mirrors,在 copy_into 之後)去改假 claude_root。


def _t169_git(t, *args):
    return _t156_subprocess.run(["git"] + list(args), cwd=str(t), capture_output=True)


def _t169_repo_state(t):
    """HEAD、index(ls-files -s 全文)、tracked / untracked 集合、.gitignore bytes、repo-local config 全文、
    .git/hooks 內容、core.hooksPath。"""
    head = _t169_git(t, "rev-parse", "--verify", "-q", "HEAD")
    hp = _t169_git(t, "config", "--get", "core.hooksPath")
    gi = t / ".gitignore"
    hooks_dir = t / ".git" / "hooks"
    hooks = {}
    if hooks_dir.is_dir():
        for p in sorted(hooks_dir.iterdir()):
            hooks[p.name] = p.read_bytes() if p.is_file() else "<dir>"
    return {
        "head": (head.returncode, head.stdout),
        "index": _t169_git(t, "ls-files", "-s", "-z").stdout,
        "tracked": set(_t169_git(t, "ls-files", "-z").stdout.split(b"\0")),
        "untracked": set(_t169_git(t, "ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0")),
        "gitignore": gi.read_bytes() if gi.exists() else None,
        "config": _t169_git(t, "config", "--local", "--list", "-z").stdout,
        "hooks": hooks,
        "hooksPath": (hp.returncode, hp.stdout),
    }


def _t169_worktree(t):
    """`.git/` 以外的全部路徑(含 ignored):檔 → sha256,目錄 → "<dir>"。"""
    out = {}
    for dp, dns, fns in os.walk(str(t)):
        rel_dir = os.path.relpath(dp, str(t)).replace("\\", "/")
        if rel_dir == ".git" or rel_dir.startswith(".git/"):
            continue
        if rel_dir != ".":
            out[rel_dir] = "<dir>"
        for fn in fns:
            rel = fn if rel_dir == "." else rel_dir + "/" + fn
            if rel.startswith(".git/"):
                continue
            with open(os.path.join(dp, fn), "rb") as f:
                out[rel] = _t169_sha(f.read())
    return out


def _t169_change_after_write(mod, monkeypatch, claude):
    """包住 build_mirrors:原步驟照跑(框架檔已部分寫入),之後改假 claude_root 的 synced 檔。"""
    real = mod.build_mirrors

    def wrapped(target):
        made = real(target)
        claude.joinpath(*_T169_SKILL_REL).write_bytes(b"# t169 synced skill changed after approval\n")
        return made
    monkeypatch.setattr(mod, "build_mirrors", wrapped)


def _t169_rollback_case(tmp_path, monkeypatch, capsys, tag, target):
    """共用流程:取得核准 hash → 包住寫入步驟 → 帶 hash 重跑。回 (mod, cands, h1, 結束碼, 輸出, 前狀態, 前工作樹)。"""
    claude = _t169_home_dir(tmp_path)
    mod, cands = _t169_mod(tmp_path, monkeypatch, tag)
    _t169_run(mod, target, capsys)
    _f1, h1 = _t169_only_candidate(cands)
    state0, tree0 = _t169_repo_state(target), _t169_worktree(target)
    _t169_change_after_write(mod, monkeypatch, claude)
    code, out = _t169_run(mod, target, capsys, approve_inventory=h1)
    return mod, cands, h1, code, out, state0, tree0


def _t169_home_dir(tmp_path):
    return tmp_path / "t169-home" / ".claude"


class TestTicket169Rollback:

    def _assert_restored(self, mod, cands, h1, code, out, state0, tree0, target):
        want = getattr(mod, "EXIT_REVERIFY_ROLLED_BACK", u"<install 未定義 EXIT_REVERIFY_ROLLED_BACK>")
        assert code == want, out
        assert code not in (0, None, mod.EXIT_INVENTORY_PENDING, mod.EXIT_INVENTORY_MISMATCH,
                            mod.EXIT_CANDIDATE_CORRUPT), code
        assert _t169_repo_state(target) == state0, "復原後 repo 狀態與開始前不同"
        assert _t169_worktree(target) == tree0, "復原後工作樹(含 ignored)與開始前不同"
        new = [p for p in _t169_candidates(cands) if p.name[:-len(".json")] != h1]
        assert len(new) == 1, new
        h2 = new[0].name[:-len(".json")]
        assert h2 != h1 and _t169_sha(new[0].read_bytes()) == h2
        assert h2 in out, out

    def test_candidate_rollback_after_partial_write_restores_exact_state(self, tmp_path, monkeypatch, capsys):
        """核准後、框架檔已部分寫入時 synced 改變 ⇒ 重驗不一致 ⇒ 停止、沒有 commit、全部復原;新候選與新 hash。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        res = _t169_rollback_case(tmp_path, monkeypatch, capsys, "rb_partial", t)
        self._assert_restored(*res, target=t)

    def test_candidate_rollback_keeps_preexisting_ignored_paths(self, tmp_path, monkeypatch, capsys):
        """開始前已存在、被忽略的目錄與檔(.venv-gates、installer 會 rmtree 重建的 .claude/skills、
        installer 會寫入的 .dev/)在復原後仍存在且 bytes 相同;不被當成本次新建而刪除。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
            f.write("/.claude/skills/\n/.dev/\n")
        (t / ".claude" / "skills" / "old-skill").mkdir(parents=True)
        (t / ".claude" / "skills" / "old-skill" / "SKILL.md").write_bytes(b"# preexisting ignored skill\n")
        (t / ".dev").mkdir()
        (t / ".dev" / "keep.txt").write_bytes(b"preexisting ignored note\n")
        venv_files = {p: p.read_bytes() for p in (t / ".venv-gates").rglob("*") if p.is_file()}
        res = _t169_rollback_case(tmp_path, monkeypatch, capsys, "rb_ignored", t)
        self._assert_restored(*res, target=t)
        assert (t / ".claude" / "skills" / "old-skill" / "SKILL.md").read_bytes() == b"# preexisting ignored skill\n"
        assert (t / ".dev" / "keep.txt").read_bytes() == b"preexisting ignored note\n"
        assert not (t / ".dev" / "pipeline.json").exists()
        assert {p: p.read_bytes() for p in (t / ".venv-gates").rglob("*") if p.is_file()} == venv_files

    def test_candidate_rollback_failure_hard_fails(self, tmp_path, monkeypatch, capsys):
        """復原中某一步失敗 ⇒ hard fail(結束碼與「已復原」不同);訊息說未恢復、不說已恢復;不再呼叫其他修復步驟。"""
        claude = _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "rb_fail")
        _t169_run(mod, t, capsys)
        _f1, h1 = _t169_only_candidate(cands)
        calls = {"rollback": 0, "remove": 0, "restore": 0, "restore_dir": 0}
        real_rollback = mod._rollback

        def spy_rollback(*a, **k):
            calls["rollback"] += 1
            return real_rollback(*a, **k)

        def failing_remove(*a, **k):
            calls["remove"] += 1
            raise OSError("t169 injected rollback failure")

        def spy_restore(*a, **k):
            calls["restore"] += 1

        def spy_restore_dir(*a, **k):
            calls["restore_dir"] += 1
        monkeypatch.setattr(mod, "_rollback", spy_rollback)
        monkeypatch.setattr(mod, "_rb_remove", failing_remove)
        monkeypatch.setattr(mod, "_rb_restore", spy_restore)
        monkeypatch.setattr(mod, "_rb_restore_dir", spy_restore_dir)
        _t169_change_after_write(mod, monkeypatch, claude)
        code, out = _t169_run(mod, t, capsys, approve_inventory=h1)
        assert code == mod.EXIT_ROLLBACK_FAILED and code != mod.EXIT_REVERIFY_ROLLED_BACK, out
        assert u"未恢復" in out and u"已恢復" not in out, out
        assert calls["rollback"] == 1 and calls["remove"] == 1, calls
        assert calls["restore"] == 0 and calls["restore_dir"] == 0, calls

    def test_candidate_rollback_not_used_after_first_commit(self, tmp_path, monkeypatch, capsys):
        """第一個 commit 之後的步驟失敗 ⇒ 復原函式不被呼叫(R7)。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "rb_after_commit")
        _t169_run(mod, t, capsys)
        _f1, h1 = _t169_only_candidate(cands)
        head0 = _t169_git(t, "rev-parse", "HEAD").stdout
        calls = []
        monkeypatch.setattr(mod, "_rollback", lambda *a, **k: calls.append(a))

        def boom(*a, **k):
            raise RuntimeError("t169 failure after the first commit")
        monkeypatch.setattr(mod, "generate_legacy_list", boom)
        with pytest.raises(RuntimeError):
            mod.main(str(t), approve_inventory=h1)
        assert calls == [], calls
        assert _t169_git(t, "rev-parse", "HEAD").stdout != head0, "第一個 commit 沒有發生"

    def test_candidate_rollback_unborn_target(self, tmp_path, monkeypatch, capsys):
        """UNBORN 目標同第一條情境 ⇒ 仍無 commit、狀態與開始前相同。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_unborn_target(tmp_path)
        res = _t169_rollback_case(tmp_path, monkeypatch, capsys, "rb_unborn", t)
        self._assert_restored(*res, target=t)
        assert _t169_git(t, "rev-parse", "--verify", "-q", "HEAD").returncode != 0


# ══════════════════════════════════════════════════════════════════════════
# 票 171 —— installer 把上游已核准的 synced contract 帶到下游候選(D1～D6)
# ══════════════════════════════════════════════════════════════════════════
#
# 本段釘住的介面:
#   install.inventory_candidate(target, claude_root=..., upstream_head=..., upstream_inventory=None)
#   install.upstream_inventory_head(root=None)   D1 的 HEAD 讀取函式(None ⇒ 上游 repo)
# 隔離:claude_root 一律是 tmp;走 main 的兩條另把家目錄指到 tmp,候選根目錄換成 tmp(`_t169_mod`)。
# 新增能力類 = 6 條;相容性基線類 = test_t171_no_contracts_unchanged_bytes。

_T171_BKT = "t171bkt"
_T171_UUID = b"12345678-1234-4234-8234-123456789abc"
_T171_LCR = _T171_UUID + b" "
_T171_SK = _T171_UUID + b" alpha,beta"
_T171_MJ_ID = "marketplace_t171a"


def _t171_mj_bytes(mid=_T171_MJ_ID):
    doc = {"etag": "t171etag", "parserVersion": 1002,
           "rows": [{"name": "anthropic-plugin-directory", "display_name": "Anthropic Directory",
                     "scope": "default", "source": {"source": "claudeai"}, "id": mid,
                     "updated_at": "2026-11-10T00:00:00Z"}]}
    return _t169_json.dumps(doc).encode("utf-8")


_T171_FILES = {"sk": ("skills", ".last-complete-round"), "lcr": ("plugins", ".last-complete-round"),
               "mj": ("plugins", ".marketplaces.json")}
_T171_NAMES = {"sk": "synced-skills-last-round-v1", "lcr": "synced-last-round-v1",
               "mj": "synced-marketplaces-v1"}


def _t171_claude(base, contracts=("sk", "lcr", "mj"), mj_id=_T171_MJ_ID, overrides=None):
    """假 claude_root:skills 與 plugins 兩根各一個 bucket(含 marker)、數個一般檔與指定的契約檔。"""
    claude = base / ".claude"
    for root in ("skills", "plugins"):
        synced = claude / root / "synced"
        (synced / _T171_BKT).mkdir(parents=True)
        (synced / (".bucket-" + _T171_BKT)).write_bytes(b"t171 marker\n")
    (claude / "skills" / "synced" / _T171_BKT / "SKILL.md").write_bytes(b"# t171 synced skill\n")
    (claude / "skills" / "synced" / _T171_BKT / "ref").mkdir()
    (claude / "skills" / "synced" / _T171_BKT / "ref" / "notes.md").write_bytes(b"t171 notes\n")
    (claude / "plugins" / "synced" / _T171_BKT / "plugin.json").write_bytes(b"{}\n")
    content = {"sk": _T171_SK, "lcr": _T171_LCR, "mj": _t171_mj_bytes(mj_id)}
    content.update(overrides or {})
    for key in contracts:
        root, name = _T171_FILES[key]
        (claude / root / "synced" / _T171_BKT / name).write_bytes(content[key])
    return claude


def _t171_contract_entry(key, mj_id=_T171_MJ_ID):
    pins = {"id_sha256": _t169_sha(mj_id.encode("utf-8"))} if key == "mj" else {}
    root, name = _T171_FILES[key]
    return {"path": "%s/<bucket>/%s" % (root, name), "contract": {"name": _T171_NAMES[key], "pins": pins},
            "note": u"t171 upstream note(不得被照抄)"}


def _t171_upstream(contracts=("sk", "lcr", "mj"), mj_id=_T171_MJ_ID):
    """上游名冊:一筆 sha256 項目(不承接)+ 指定的 contract 項目;無 contract ⇒ version 1。"""
    entries = [{"path": "skills/<bucket>/SKILL.md", "sha256": "0" * 64, "note": u"t171 upstream note"}]
    entries.extend(_t171_contract_entry(k, mj_id) for k in contracts)
    return {"schema": "monkeyleash.extension-inventory", "version": 2 if contracts else 1, "entries": entries}


def _t171_inv(data):
    return _t169_json.loads(data.decode("utf-8"))["inventory"]


def _t171_by_path(inv):
    return dict((e["path"], e) for e in inv["entries"])


class TestTicket171CarriesSyncedContracts:

    def test_t171_contracts_carried_as_v2(self, tmp_path, monkeypatch, capsys):
        """AC-1:上游 3 條 contract、本機三檔都在且合法 ⇒ version 2;三條為 contract 項目(name／pins 同上游、
        note 為 installer 自己的字串);其餘仍為 sha256。D6:待核准輸出印筆數與名稱,不印 pins 值。"""
        claude = _t171_claude(tmp_path / "home")
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t171_v2", "install.py")
        up = _t171_upstream()
        data, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=up)
        inv = _t171_inv(data)
        assert inv["version"] == 2, inv
        got = _t171_by_path(inv)
        for want in up["entries"][1:]:
            e = got[want["path"]]
            assert set(e) == {"path", "contract", "note"}, e
            assert e["contract"] == want["contract"], e
            assert e["note"] != want["note"] and u"171" in e["note"], e
        rest = [e for p, e in got.items() if p not in [w["path"] for w in up["entries"][1:]]]
        assert rest and all(set(e) == {"path", "sha256", "note"} for e in rest), rest
        assert "skills/<bucket>/SKILL.md" in got and got["skills/<bucket>/SKILL.md"]["sha256"] != "0" * 64

        _t169_home(tmp_path, monkeypatch)
        mod2, _cands = _t169_mod(tmp_path, monkeypatch, "t171_v2_out")
        home_claude = _t169_home_dir(tmp_path)
        for key in ("sk", "lcr", "mj"):
            root, name = _T171_FILES[key]
            base = home_claude / root / "synced"
            if not (base / "t169bucket").is_dir():
                (base / "t169bucket").mkdir(parents=True)
                (base / ".bucket-t169bucket").write_bytes(b"t169bucket\n")
            (base / "t169bucket" / name).write_bytes({"sk": _T171_SK, "lcr": _T171_LCR,
                                                       "mj": _t171_mj_bytes()}[key])
        monkeypatch.setattr(mod2, "upstream_inventory_head", lambda root=None: up)
        t2 = _t169_target(tmp_path, "target-out")
        _code, out = _t169_run(mod2, t2, capsys)
        assert u"承接上游 contract 3 筆" in out, out
        for name in _T171_NAMES.values():
            assert name in out, out
        assert up["entries"][3]["contract"]["pins"]["id_sha256"] not in out, out

    def test_t171_no_contracts_unchanged_bytes(self, tmp_path):
        """AC-2(相容性基線):步驟一以票 171 前的呼叫方式產生 bytes 並印基準 SHA-256;
        步驟二才走新參數(上游無 contract;上游有 contract 但本機都不存在),bytes 必須與步驟一相同。

        基準 SHA-256 的對象:candidate canonical bytes,但 `target` 兩欄(tmp 路徑與 commit hash,
        每次 pytest 都不同)先換成固定字樣;其餘逐位元照原樣。步驟二的比對用未正規化的原始 bytes。"""
        claude = _t171_claude(tmp_path / "home", contracts=())
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t171_base", "install.py")
        base, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40)
        doc = _t169_json.loads(base.decode("utf-8"))
        doc["target"] = {"path": "<t171-target>", "head": "<t171-head>"}
        norm = _t169_json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        print("T171_BASELINE_SHA256 %s" % _t169_sha(norm))
        assert _t171_inv(base)["version"] == 1
        for up in (_t171_upstream(contracts=()), _t171_upstream()):
            data, _h2 = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                                upstream_inventory=up)
            assert data == base, up["version"]

    def test_t171_contract_check_failure_zero_write(self, tmp_path, monkeypatch, capsys):
        """AC-3:本機一個契約檔不合法 ⇒ inventory_candidate SystemExit(只帶類別/欄位代碼、不帶檔案內容);
        走 main ⇒ 停止、target 零寫入、候選根目錄沒有任何候選檔。"""
        bad = b"NOT-A-UUID-t171-secret-content-xxxxx "
        claude = _t171_claude(tmp_path / "home", overrides={"lcr": bad})
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t171_bad", "install.py")
        with pytest.raises(SystemExit) as e:
            mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                    upstream_inventory=_t171_upstream())
        msg = str(e.value.code)
        assert u"contract_format/uuid" in msg, msg
        assert "t171-secret" not in msg, msg

        _t169_home(tmp_path, monkeypatch)
        home_claude = _t169_home_dir(tmp_path)
        base = home_claude / "plugins" / "synced"
        (base / "t169bucket").mkdir(parents=True)
        (base / ".bucket-t169bucket").write_bytes(b"t169bucket\n")
        (base / "t169bucket" / ".last-complete-round").write_bytes(bad)
        mod2, cands = _t169_mod(tmp_path, monkeypatch, "t171_bad_main")
        monkeypatch.setattr(mod2, "upstream_inventory_head", lambda root=None: _t171_upstream())
        t2 = _t169_target(tmp_path, "target-bad")
        before = _t156_snapshot(t2)
        code, out = _t169_run(mod2, t2, capsys)
        assert code not in (0, None, mod2.EXIT_INVENTORY_PENDING), out
        assert _t156_snapshot(t2) == before, "契約檔驗證失敗仍寫入了 target"
        assert _t169_candidates(cands) == [], "契約檔驗證失敗仍寫出了候選檔"
        assert "t171-secret" not in out, out

    def test_t171_partial_presence(self, tmp_path):
        """上游 3 條、本機只有 skills 的 `.last-complete-round` ⇒ 只承接 1 條、version 2;另兩條不出現。"""
        claude = _t171_claude(tmp_path / "home", contracts=("sk",))
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t171_partial", "install.py")
        data, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=_t171_upstream())
        inv = _t171_inv(data)
        assert inv["version"] == 2, inv
        carried = [e for e in inv["entries"] if "contract" in e]
        assert [e["contract"]["name"] for e in carried] == ["synced-skills-last-round-v1"], carried
        paths = set(_t171_by_path(inv))
        assert "plugins/<bucket>/.last-complete-round" not in paths
        assert "plugins/<bucket>/.marketplaces.json" not in paths

    def test_t171_hash_binds_pins(self, tmp_path):
        """上游 contract 的 pins 不同 ⇒ candidate hash 不同。
        `synced-marketplaces-v1` 的 pins 綁本機檔的 id,只改 pins 會讓契約驗證失敗;所以兩個情境各自
        id 與 pins 成對,而 contract 項目不含檔案 hash —— 兩份候選唯一的差別就是 pins。"""
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t171_pins", "install.py")
        out = {}
        for mid in ("marketplace_t171a", "marketplace_t171b"):
            claude = _t171_claude(tmp_path / mid, mj_id=mid)
            out[mid] = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                               upstream_inventory=_t171_upstream(mj_id=mid))
        (da, ha), (db, hb) = out["marketplace_t171a"], out["marketplace_t171b"]
        assert ha != hb
        ia, ib = _t171_by_path(_t171_inv(da)), _t171_by_path(_t171_inv(db))
        diff = [p for p in set(ia) | set(ib) if ia.get(p) != ib.get(p)]
        assert diff == ["plugins/<bucket>/.marketplaces.json"], diff
        assert ia[diff[0]]["contract"]["pins"] != ib[diff[0]]["contract"]["pins"]

    def test_t171_installed_target_r10_synced_verified(self, tmp_path, monkeypatch, capsys):
        """AC-4:帶正確 hash 完成安裝 ⇒ 下游名冊 version 2;下游自己的 redlight 判 synced ⇒ verified True。"""
        _t169_home(tmp_path, monkeypatch)
        home_claude = _t169_home_dir(tmp_path)
        _t169_shutil.rmtree(str(home_claude / "skills"))
        built = _t171_claude(tmp_path / "t171-src")
        for root in ("skills", "plugins"):
            _t169_shutil.copytree(str(built / root), str(home_claude / root))
        t = _t169_target(tmp_path, real_venv=True)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t171_r10")
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t171_upstream())
        _t169_run(mod, t, capsys)
        _f, h = _t169_only_candidate(cands)
        capsys.readouterr()
        mod.main(str(t), approve_inventory=h)
        capsys.readouterr()
        with open(str(t / ".agents" / "extension-inventory.json"), encoding="utf-8") as fh:
            inv = _t169_json.load(fh)
        assert inv["version"] == 2 and len([e for e in inv["entries"] if "contract" in e]) == 3, inv
        rl = _g_load_from(t / ".claude" / "hooks" / "redlight.py", "t171_target_redlight")
        report = rl.extension_report(str(t), str(home_claude))
        v = rl.synced_verification(report["inventory"], report["surfaces"], claude_root=str(home_claude))
        assert v["verified"] is True, v

    def test_t171_source_is_head_not_worktree(self, tmp_path):
        """AC-5:D1 的 HEAD 讀取函式只取 HEAD blob —— 工作樹名冊與 HEAD 不同時回 HEAD 版;
        把它的結果交給 inventory_candidate ⇒ 照 HEAD 版承接。"""
        repo = _t156_clean_git_target(tmp_path, "upstream-repo")
        head_doc = _t171_upstream()
        (repo / ".agents").mkdir()
        inv_path = repo / ".agents" / "extension-inventory.json"
        inv_path.write_text(_t169_json.dumps(head_doc), encoding="utf-8")
        _t156_git(repo, "add", ".agents/extension-inventory.json")
        _t156_git(repo, "commit", "-q", "-m", "t171 inventory")
        inv_path.write_text(_t169_json.dumps(_t171_upstream(contracts=())), encoding="utf-8")
        mod = _load("install_t171_head", "install.py")
        reader = getattr(mod, "upstream_inventory_head", None)
        assert reader is not None, "install 沒有 upstream_inventory_head"
        got = reader(str(repo))
        assert got == head_doc, got
        claude = _t171_claude(tmp_path / "home")
        t = _t156_clean_git_target(tmp_path)
        data, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=got)
        assert _t171_inv(data)["version"] == 2


# ══════════════════════════════════════════════════════════════════════════
# 票 172 —— installer 不帶位元碼(AC-1)、「已強制帶過去」清單只列真的複製的檔(AC-2)
# ══════════════════════════════════════════════════════════════════════════
#
# 隔離:來源 repo 一律是 tmp(monkeypatch SRC_ROOT),或以 monkeypatch 換掉列舉函式;
# 走 main 的條目把家目錄與候選根目錄都換成 tmp(`_t169_home`／`_t169_mod`)。紅燈類 = 全部 4 條。

_T172_BYTECODE = (".claude/patches/__pycache__/a.cpython-311.pyc", ".claude/hooks/sub/__pycache__/b.cpython-311.pyc",
                  ".agents/skills/s/__pycache__/c.pyc", "tests/fixtures/hooks/__pycache__/d.pyc",
                  ".claude/portable/e.pyo", ".claude/hooks/F.PYC")
_T172_TRACKED = (_T172_BYTECODE[0], _T172_BYTECODE[5])
_T172_UNTRACKED = (_T172_BYTECODE[1], _T172_BYTECODE[2])
_T172_IGNORED = (_T172_BYTECODE[3], _T172_BYTECODE[4])
_T172_FORCED_TITLE = u"已強制帶過去"


def _t172_write(root, rel, data=b"t172\n"):
    p = root.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _t172_forced_section(out):
    """「已強制帶過去」標題之後、到第一個空行為止的清單行(去掉縮排)。沒有標題 ⇒ None。"""
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if _T172_FORCED_TITLE in line:
            got = []
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    break
                got.append(nxt.strip())
            return got
    return None


def _t172_installed_out(tmp_path, monkeypatch, capsys, tag, hidden):
    """真實安裝一次(先產候選、再帶 hash):來源列舉固定為安裝前的現況,ignored 清單換成 `hidden`。回全部輸出。"""
    _t169_home(tmp_path, monkeypatch)
    t = _t169_target(tmp_path, "target-" + tag, real_venv=True)
    mod, cands = _t169_mod(tmp_path, monkeypatch, tag)
    frozen = mod.source_files()
    monkeypatch.setattr(mod, "source_files", lambda: frozen)
    monkeypatch.setattr(mod, "ignored_framework_files", lambda: list(hidden))
    _t169_run(mod, t, capsys)
    _f, h = _t169_only_candidate(cands)
    capsys.readouterr()
    mod.main(str(t), approve_inventory=h)
    cap = capsys.readouterr()
    return cap.out + cap.err


class TestTicket172BytecodeAndForcedList:

    def test_t172_bytecode_never_in_copy_bucket(self, tmp_path, monkeypatch):
        """AC-1:tracked / untracked / ignored 三種來源、多個 copy 目錄與深度、大寫副檔名的位元碼,
        都不進 classify 的 copy 桶;正常框架檔仍在。ignored_framework_files() 也不含位元碼。"""
        src = _t156_clean_git_target(tmp_path, "t172-src")
        for rel in _T172_TRACKED + (".claude/patches/ok.py",):
            _t172_write(src, rel)
        _t172_write(src, ".gitignore", b"tests/fixtures/hooks/__pycache__/\n*.pyo\n")
        _t156_git(src, "add", "-f", *(_T172_TRACKED + (".claude/patches/ok.py", ".gitignore")))
        _t156_git(src, "commit", "-q", "-m", "t172 tracked")
        for rel in _T172_UNTRACKED + _T172_IGNORED:
            _t172_write(src, rel)
        ignored = _t156_git(src, "ls-files", "--others", "--ignored", "--exclude-standard").stdout.decode()
        assert set(_T172_IGNORED) <= set(ignored.split()), ignored
        mod = _load("install_t172_classify", "install.py")
        monkeypatch.setattr(mod, "SRC_ROOT", str(src))
        all_files, _u = mod.source_files()
        assert set(_T172_TRACKED) <= set(all_files), all_files
        buckets, _n = mod.classify(all_files)
        assert ".claude/patches/ok.py" in buckets["copy"], buckets["copy"]
        assert set(buckets["copy"]).isdisjoint(_T172_BYTECODE), buckets["copy"]
        assert set(mod.ignored_framework_files()).isdisjoint(_T172_BYTECODE)

    def test_t172_bytecode_not_copied_by_main(self, tmp_path, monkeypatch):
        """AC-1 端到端:main 實際交給 copy_into 的路徑不含任何位元碼(copy_into 換成記錄後中止,不寫 target)。"""
        _t169_home(tmp_path, monkeypatch)
        t = _t169_target(tmp_path, "target-t172-main")
        mod, _cands = _t169_mod(tmp_path, monkeypatch, "t172_main")
        monkeypatch.setattr(mod, "source_files",
                            lambda: ([".claude/hooks/gate.py"] + list(_T172_BYTECODE), []))
        monkeypatch.setattr(mod, "_approve_inventory", lambda *a, **k: ({}, "0" * 64))
        seen = []

        class _T172Stop(Exception):
            pass

        def record(target, paths):
            seen.extend(paths)
            raise _T172Stop()
        monkeypatch.setattr(mod, "copy_into", record)
        with pytest.raises(BaseException):
            mod.main(str(t))
        assert ".claude/hooks/gate.py" in seen, seen
        assert set(seen).isdisjoint(_T172_BYTECODE), seen

    def test_t172_forced_list_only_actually_copied(self, tmp_path, monkeypatch, capsys):
        """AC-2:ignored = 框架檔 + .dev/ 的 generate + 位元碼 ⇒ 清單只有那個框架檔。"""
        hidden = [".claude/hooks/gate.py", ".dev/reports/t172-x.md",
                  ".claude/hooks/__pycache__/t172x.cpython-311.pyc"]
        out = _t172_installed_out(tmp_path, monkeypatch, capsys, "t172_list", hidden)
        listed = _t172_forced_section(out)
        assert listed == [".claude/hooks/gate.py"], (listed, out)
        assert "t172-x.md" not in out and "t172x" not in out, out

    def test_t172_no_forced_list_when_nothing_copied(self, tmp_path, monkeypatch, capsys):
        """AC-2:ignored 只有 .dev/ 的 generate 與位元碼 ⇒ 不印「已強制帶過去」標題行。"""
        hidden = [".dev/reports/t172-y.md", ".dev/pipeline.json", ".claude/patches/__pycache__/t172y.pyc"]
        out = _t172_installed_out(tmp_path, monkeypatch, capsys, "t172_none", hidden)
        assert _T172_FORCED_TITLE not in out, out


# ══════════════════════════════════════════════════════════════════════════
# 票 174 —— installer 承接 synced-marketplaces-v2(AC-7、AC-8 installer 部分;規格唯一來源＝票 174 §3.4、§5)
# ══════════════════════════════════════════════════════════════════════════
#
# 沿用票 171 夾具(`_t171_claude`、`_t171_upstream`、`_t156_clean_git_target`、`_t171_inv`、`_t171_by_path`),
# 上游名冊以 `upstream_inventory` 注入、claude_root 為 tmp;不讀真實名冊或真實家目錄。
# docstring 第一行「預期紅燈原因」代號(寫於任何 pytest 執行前):R-A = v2 契約名稱目前未知
# (上游名冊整份過不了 `_extension_inventory_ok` ⇒ 現於 `_carry_contracts` 開頭 SystemExit)。

_T174I_V2 = "synced-marketplaces-v2"
_T174I_MARK = "LEAKMARK174"
_T174I_MJ_REL = "plugins/<bucket>/.marketplaces.json"


def _t174i_id(n):
    return "marketplace_t174i%02d" % n


def _t174i_pins(*ns):
    return {"rows": [{"id_sha256": _t169_sha(_t174i_id(n).encode("utf-8")), "name": "t174i-market-%02d" % n,
                      "display_name": "T174i Market %02d" % n, "scope": "default", "source": "claudeai"}
                     for n in ns]}


def _t174i_mj_bytes(ns, ids=None):
    rows = []
    for i, n in enumerate(ns):
        rows.append({"name": "t174i-market-%02d" % n, "display_name": "T174i Market %02d" % n, "scope": "default",
                     "source": {"source": "claudeai"}, "id": (ids or {}).get(i, _t174i_id(n)),
                     "updated_at": "2026-12-04T00:00:00Z"})
    return _t169_json.dumps({"etag": "t174ietag", "parserVersion": 1002, "rows": rows}).encode("utf-8")


def _t174i_upstream(pins):
    """上游名冊:票 171 的 sk／lcr 兩條 contract + 一條 v2 項目(version 2)。"""
    up = _t171_upstream(contracts=("sk", "lcr"))
    up["entries"].append({"path": _T174I_MJ_REL, "contract": {"name": _T174I_V2, "pins": pins},
                          "note": u"t174 upstream note"})
    return up


def _t174i_candidate(mod, t, claude, up):
    try:
        return mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                       upstream_inventory=up)
    except SystemExit as e:
        pytest.fail("SystemExit: %s" % (e.code,))


class TestTicket174CarriesMarketplacesV2:

    def test_t174_ac7a_v2_carried(self, tmp_path):
        """預期紅燈原因：R-A(上游名冊含未知名稱 ⇒ 現 SystemExit「上游 HEAD 名冊沒有通過」)。
        AC-7(a):上游 v2 項目、本機檔 2 筆符合 ⇒ 承接成功;contract.name 相同、pins 結構與值相等。"""
        claude = _t171_claude(tmp_path / "home", overrides={"mj": _t174i_mj_bytes((1, 2))})
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t174_v2", "install.py")
        up = _t174i_upstream(_t174i_pins(1, 2))
        data, _h = _t174i_candidate(mod, t, claude, up)
        inv = _t171_inv(data)
        assert inv["version"] == 2, inv
        e = _t171_by_path(inv)[_T174I_MJ_REL]
        assert set(e) == {"path", "contract", "note"}, e
        assert e["contract"]["name"] == _T174I_V2, e
        assert e["contract"]["pins"] == up["entries"][-1]["contract"]["pins"], e

    def test_t174_ac7b_not_observed_skipped(self, tmp_path):
        """預期紅燈原因：R-A(上游名冊含未知名稱 ⇒ 現 SystemExit,不是略過)。
        AC-7(b):本機沒有 `.marketplaces.json` ⇒ v2 項目略過、不中止;候選裡沒有該路徑。"""
        claude = _t171_claude(tmp_path / "home", contracts=("sk", "lcr"))
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t174_skip", "install.py")
        data, _h = _t174i_candidate(mod, t, claude, _t174i_upstream(_t174i_pins(1, 2)))
        assert _T174I_MJ_REL not in _t171_by_path(_t171_inv(data))

    def test_t174_ac7c_mismatch_exits_zero_write(self, tmp_path):
        """預期紅燈原因：R-A(現 SystemExit 訊息為「上游 HEAD 名冊沒有通過」,不是 v2 驗證失敗代碼)。
        AC-7(c)+AC-8:本機檔 id 帶標記字且不在 pins ⇒ SystemExit 帶 contract_pin/rows[0].id、不含標記字;
        target 零寫入。"""
        claude = _t171_claude(tmp_path / "home",
                              overrides={"mj": _t174i_mj_bytes((1,), ids={0: "marketplace_" + _T174I_MARK})})
        t = _t156_clean_git_target(tmp_path)
        before = _t156_snapshot(t)
        mod = _load("install_t174_bad", "install.py")
        with pytest.raises(SystemExit) as e:
            mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                    upstream_inventory=_t174i_upstream(_t174i_pins(1)))
        msg = str(e.value.code)
        assert _T174I_MARK not in msg, msg
        assert u"contract %s 驗證失敗" % _T174I_V2 in msg, msg
        assert u"contract_pin/rows[0].id" in msg, msg
        assert _t156_snapshot(t) == before, "v2 驗證失敗仍寫入了 target"


# ── 票 174 §8：installer 承接 synced-last-round-v2（AC-13、AC-14）──
#
# 沿用票 171 夾具(`_t171_claude`、`_t171_upstream`、`_t156_clean_git_target`、`_t156_snapshot`、
# `_t171_inv`、`_t171_by_path`),只呼叫不修改;claude_root 為 tmp,上游名冊以 upstream_inventory 注入。
# 假 UUID 為自編的小寫 v4 形狀。每個 assert 訊息以 ACTUAL= 開頭帶出實際結果。

_T174S8I_V2 = "synced-last-round-v2"
_T174S8I_REL = "plugins/<bucket>/.last-complete-round"
_T174S8I_MARK = "LEAKMARK174S8"
_T174S8I_UUID = b"7c6b5a49-3827-4165-9a8b-7c6d5e4f3a2b"
_T174S8I_SP = bytes([0x20])
_T174S8I_GOOD = _T174S8I_UUID + _T174S8I_SP + b"zxcvbnmlk-poiuyt"


def _t174s8i_upstream():
    """上游名冊:票 171 的 sk contract + 一條 synced-last-round-v2 項目(pins {})。"""
    up = _t171_upstream(contracts=("sk",))
    up["entries"].append({"path": _T174S8I_REL, "contract": {"name": _T174S8I_V2, "pins": {}},
                          "note": u"t174s8 upstream note"})
    return up


def _t174s8i_run(mod, t, claude):
    """回 (候選 bytes, None);SystemExit ⇒ (None, 訊息)。"""
    try:
        data, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=_t174s8i_upstream())
    except SystemExit as e:
        return None, str(e.code)
    return data, None


def _t174s8i_actual(msg):
    return "ACTUAL=%s" % (msg if msg is not None else "NOT_RAISED")


class TestTicket174S8CarriesLastRoundV2:

    def test_t174s8_ac13a_v2_carried(self, tmp_path):
        """AC-13(a):上游 v2 項目、本機檔符合 ⇒ 承接成功;contract.name 相同、pins 為 {}。"""
        claude = _t171_claude(tmp_path / "home", contracts=("sk", "lcr"), overrides={"lcr": _T174S8I_GOOD})
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t174s8_a", "install.py")
        data, msg = _t174s8i_run(mod, t, claude)
        assert msg is None, "ACTUAL=%s" % msg
        e = _t171_by_path(_t171_inv(data)).get(_T174S8I_REL)
        assert e is not None and set(e) == {"path", "contract", "note"}, "ACTUAL=%r" % (e,)
        assert e["contract"]["name"] == _T174S8I_V2, "ACTUAL=%r" % (e["contract"]["name"],)
        assert e["contract"]["pins"] == {}, "ACTUAL=%r" % (e["contract"]["pins"],)

    def test_t174s8_ac13b_not_observed_skipped(self, tmp_path):
        """AC-13(b):本機本輪沒觀測到該路徑 ⇒ v2 項目略過、不中止。"""
        claude = _t171_claude(tmp_path / "home", contracts=("sk",))
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t174s8_b", "install.py")
        data, msg = _t174s8i_run(mod, t, claude)
        assert msg is None, "ACTUAL=%s" % msg
        paths = sorted(_t171_by_path(_t171_inv(data)))
        assert _T174S8I_REL not in paths, "ACTUAL=%r" % (paths,)

    def test_t174s8_ac13c_unresolvable_path_exits_zero_write(self, tmp_path, monkeypatch):
        """AC-13(c):已觀測到但實際路徑解析不了 ⇒ SystemExit、下游零寫入。"""
        claude = _t171_claude(tmp_path / "home", contracts=("sk", "lcr"), overrides={"lcr": _T174S8I_GOOD})
        t = _t156_clean_git_target(tmp_path)
        before = _t156_snapshot(t)
        mod = _load("install_t174s8_c", "install.py")
        orig = mod._source_redlight

        def _t174s8i_patched_source():
            rl = orig()
            real = rl._synced_contract_real_path

            def _only_v2_unresolvable(claude_root, logical):
                if logical == _T174S8I_REL:
                    return None
                return real(claude_root, logical)
            rl._synced_contract_real_path = _only_v2_unresolvable
            return rl
        monkeypatch.setattr(mod, "_source_redlight", _t174s8i_patched_source)
        _data, msg = _t174s8i_run(mod, t, claude)
        assert msg is not None and (u"contract %s 的實際路徑無法解析" % _T174S8I_V2) in msg, _t174s8i_actual(msg)
        assert _t156_snapshot(t) == before, "ACTUAL=TARGET_CHANGED"

    def test_t174s8_ac13d_invalid_v2_exits_zero_write(self, tmp_path):
        """AC-13(d):已觀測到但不符 v2(尾段含空白)⇒ SystemExit 帶 contract_format/tail、下游零寫入。"""
        bad = _T174S8I_UUID + _T174S8I_SP + b"abc" + _T174S8I_SP + b"def"
        claude = _t171_claude(tmp_path / "home", contracts=("sk", "lcr"), overrides={"lcr": bad})
        t = _t156_clean_git_target(tmp_path)
        before = _t156_snapshot(t)
        mod = _load("install_t174s8_d", "install.py")
        _data, msg = _t174s8i_run(mod, t, claude)
        ok = msg is not None and (u"contract %s 驗證失敗" % _T174S8I_V2) in msg and "contract_format/tail" in msg
        assert ok, _t174s8i_actual(msg)
        assert _t156_snapshot(t) == before, "ACTUAL=TARGET_CHANGED"

    def test_t174s8_ac14_exit_message_carries_no_marker(self, tmp_path):
        """AC-14:本機檔尾段帶標記字且不合法 ⇒ SystemExit 為 v2 驗證失敗,訊息不含標記字。"""
        bad = _T174S8I_UUID + _T174S8I_SP + _T174S8I_MARK.encode("ascii") + _T174S8I_SP
        claude = _t171_claude(tmp_path / "home", contracts=("sk", "lcr"), overrides={"lcr": bad})
        t = _t156_clean_git_target(tmp_path)
        mod = _load("install_t174s8_m", "install.py")
        _data, msg = _t174s8i_run(mod, t, claude)
        assert msg is not None and _T174S8I_MARK not in msg, _t174s8i_actual(msg)
        assert (u"contract %s 驗證失敗" % _T174S8I_V2) in msg, _t174s8i_actual(msg)


# ══════════════════════════════════════════════════════════════════════════
# 票 175 第一刀(乙)—— installer 對名冊 version 6(manifest 正規化基準)的相容性
# ══════════════════════════════════════════════════════════════════════════
#
# 沿用票 171 的 helper(只呼叫不修改)。claude_root、target、上游來源一律在 tmp;每個測試先斷言在 tmp 之下。
# 正規化基準由本段 `_t175_pin` 獨立計算(合成 manifest 不含數值,A2 的序列化與 json.dumps 排序輸出一致),
# 不呼叫正式程式的正規化函式。

_T175_T0 = "2026-12-01T00:00:00Z"
_T175_T1 = "2026-12-15T08:30:00.5+08:00"
_T175_SKM = "synced-skills-manifest-v1"
_T175_SKM_REL = "skills/<bucket>/manifest.json"
_T175_DESC_MARK = "t175-desc-sentinel"


def _t175_isolated(tmp_path, *paths):
    base = os.path.normcase(os.path.realpath(str(tmp_path)))
    for p in paths:
        rp = os.path.normcase(os.path.realpath(str(p)))
        try:
            inside = os.path.commonpath([base, rp]) == base
        except ValueError:
            inside = False
        assert inside, u"隔離失敗:解析出的根目錄不在 pytest 暫存資料夾之下"


# 與每個 updatedAt 成對的頂層 lastUpdated(13 位整數,規格修訂 2026-12-22;任意值,彼此不同)。
_T175_TOP = {_T175_T0: 1700000000001, _T175_T1: 1700000000022}


def _t175_manifest(t=_T175_T0, desc=_T175_DESC_MARK):
    doc = {"lastUpdated": _T175_TOP[t], "skills": [{"name": "alpha", "source": "origin-t175", "updatedAt": t,
                                         "description": desc}]}
    return _t169_json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


def _t175_pin(data):
    doc = _t169_json.loads(data.decode("utf-8"))
    doc["lastUpdated"] = "<normalized-time>"
    for s in doc["skills"]:
        s["updatedAt"] = "<normalized-time>"
    text = _t169_json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _t169_sha(text.encode("utf-8"))


def _t175_skm_entry(pin):
    return {"path": _T175_SKM_REL, "contract": {"name": _T175_SKM, "pins": {"normalized_sha256": pin}},
            "note": u"t175 upstream note"}


def _t175_upstream_v6(pin=None, with_baseline=True):
    up = _t171_upstream(contracts=("sk",))
    up["version"] = 6
    if with_baseline:
        up["entries"].append(_t175_skm_entry(_t175_pin(_t175_manifest()) if pin is None else pin))
    return up


def _t175_claude(base, manifest_bytes, contracts=("sk",)):
    claude = _t171_claude(base, contracts=contracts)
    if manifest_bytes is not None:
        (claude / "skills" / "synced" / _T171_BKT / "manifest.json").write_bytes(manifest_bytes)
    return claude


def _t175_run(mod, t, claude, up):
    """回 (候選 bytes, None);SystemExit ⇒ (None, 訊息)。SystemExit 不外漏,讓失敗落在斷言。"""
    try:
        data, _h = mod.inventory_candidate(str(t), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=up)
    except SystemExit as e:
        return None, str(e.code)
    return data, None


# 寫死的候選內容:取自本票實作前的正式版本 41adc0350bff0eea1343128d2bc42e561fce5ef3 的原始碼字面,
# 不是執行修改後程式得到的。不在執行時讀 HEAD —— 提交之後 HEAD 就是修改後的版本,比對會變成自己比自己。
#   install.py:94-98      候選 schema / version / 兩種 note
#   install.py:1057       正規序列化:鍵排序、分隔符 , 與 :、非 ASCII 不跳脫、UTF-8
#   install.py:1091、1095 項目依路徑排序;sha256 項目為 {note, path, sha256}
#   install.py:1116       有承接 ⇒ version 2,否則 version 1;:1120-1123 頂層欄位;:1122 target 的寫法
#   redlight.py:1071-1073、1096-1098、1105  policy 的 schema / version / 欄位
# 填入的只有本測試自造的值:target 路徑與 commit、合成檔案位元組的 SHA-256(由 hashlib 算,不經受測程式)。
# hook command 以替身固定,不隨來源 repo 的 settings.json 變動。
_T175_HOOK = "t175-fixed-hook-command"
_T175_HEAD_TOP = (u'{"agent_gates_head":"1111111111111111111111111111111111111111",'
                  u'"allowlist":{"dev_mod_files":[],"mcp_json_servers":[],'
                  u'"project_settings_hook_commands":["t175-fixed-hook-command"],'
                  u'"schema":"monkeyleash.extension-allowlist","user_commands":[],"user_skill_plugins":[],"version":1},'
                  u'"inventory":{"entries":[%s],"schema":"monkeyleash.extension-inventory","version":%d},'
                  u'"schema":"monkeyleash.install-candidate","target":{"head":"%s","path":%s},"version":1}')
_T175_SHA_ITEM = u'{"note":"install-candidate(票 169)","path":"%s","sha256":"%s"}'
_T175_CONTRACT_ITEM = (u'{"contract":{"name":"%s","pins":%s},'
                       u'"note":"install-candidate(票 171 承接上游已提交名冊的 contract 項目)","path":"%s"}')


def _t175_expected_bytes(target, manifest_bytes, version):
    """version 1、2 候選的完整預期位元組。順序即路徑的碼位排序。"""
    def sha_item(path, data):
        return _T175_SHA_ITEM % (path, _t169_sha(data))
    lcr, mj, sk = ("plugins/<bucket>/.last-complete-round", "plugins/<bucket>/.marketplaces.json",
                   "skills/<bucket>/.last-complete-round")
    if version == 2:
        contracts = {lcr: _T175_CONTRACT_ITEM % ("synced-last-round-v1", u"{}", lcr),
                     mj: _T175_CONTRACT_ITEM % ("synced-marketplaces-v1", u'{"id_sha256":"%s"}'
                                                % _t169_sha(_T171_MJ_ID.encode("utf-8")), mj),
                     sk: _T175_CONTRACT_ITEM % ("synced-skills-last-round-v1", u"{}", sk)}
    else:
        contracts = {lcr: sha_item(lcr, _T171_LCR), mj: sha_item(mj, _t171_mj_bytes()), sk: sha_item(sk, _T171_SK)}
    items = [sha_item("plugins/.bucket-<bucket>", b"t171 marker\n"), contracts[lcr], contracts[mj],
             sha_item("plugins/<bucket>/plugin.json", b"{}\n"),
             sha_item("skills/.bucket-<bucket>", b"t171 marker\n"), contracts[sk],
             sha_item("skills/<bucket>/SKILL.md", b"# t171 synced skill\n"),
             sha_item(_T175_SKM_REL, manifest_bytes),
             sha_item("skills/<bucket>/ref/notes.md", b"t171 notes\n")]
    path = os.path.normcase(os.path.realpath(str(target))).replace("\\", "/")
    head = _t156_git(target, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    return (_T175_HEAD_TOP % (u",".join(items), version, head,
                              _t169_json.dumps(path, ensure_ascii=False))).encode("utf-8")


def _t175_state(target):
    """目標 repo 的四項狀態:HEAD、索引(mode / blob / 路徑)、git status(含 ignored)、
    工作樹每個資料夾與每個檔案的指紋(不含 `.git/`;連結記為 link)。"""
    tree = {}
    for dp, dns, fns in os.walk(str(target)):
        if os.path.samefile(dp, str(target)):
            dns.remove(".git")
        for name in dns + fns:
            p = os.path.join(dp, name)
            rel = os.path.relpath(p, str(target)).replace("\\", "/")
            if os.path.islink(p):
                tree[rel] = "link"
            elif os.path.isdir(p):
                tree[rel] = "dir"
            else:
                with open(p, "rb") as f:
                    tree[rel] = _t169_sha(f.read())
    return {"head": _t156_git(target, "rev-parse", "HEAD").stdout,
            "index": _t156_git(target, "ls-files", "-s").stdout,
            "status": _t156_git(target, "status", "--porcelain=v1", "--untracked-files=all", "--ignored").stdout,
            "tree": tree}


class TestTicket175InstallV6:

    @pytest.mark.parametrize("local_t", [_T175_T0, _T175_T1], ids=["same", "time-only"])
    def test_t175_v6_baseline_match_candidate_is_v6(self, tmp_path, local_t):
        """上游 v6、本機 manifest 與基準正規化相符(含只有時間戳不同)⇒ 候選為 v6、承接 manifest 契約、通過驗證。"""
        claude = _t175_claude(tmp_path / "home", _t175_manifest(local_t))
        t = _t156_clean_git_target(tmp_path)
        _t175_isolated(tmp_path, claude, t)
        mod = _load("install_t175_match", "install.py")
        up = _t175_upstream_v6()
        data, msg = _t175_run(mod, t, claude, up)
        assert msg is None, "ACTUAL=%s" % msg
        inv = _t171_inv(data)
        assert inv["version"] == 6, "ACTUAL=%r" % (inv["version"],)
        e = _t171_by_path(inv).get(_T175_SKM_REL)
        assert e is not None and e.get("contract") == up["entries"][-1]["contract"], "ACTUAL=%r" % (e,)
        assert "sha256" not in e, "ACTUAL=%r" % (e,)
        rl = mod._source_redlight()
        assert rl._extension_inventory_ok(inv) is True

    @pytest.mark.parametrize("case", ["other-content", "undecidable"])
    def test_t175_v6_local_mismatch_or_undecidable_stops(self, tmp_path, case):
        """上游 v6、本機 manifest 其他內容不符或無法判定 ⇒ SystemExit(只帶代碼、不帶內容);target 不變。"""
        local = _t175_manifest(_T175_T1, desc="changed-t175") if case == "other-content" else b"{not json"
        claude = _t175_claude(tmp_path / "home", local)
        t = _t156_clean_git_target(tmp_path)
        _t175_isolated(tmp_path, claude, t)
        before = _t156_snapshot(t)
        mod = _load("install_t175_bad_" + case, "install.py")
        _data, msg = _t175_run(mod, t, claude, _t175_upstream_v6())
        want = "contract_pin/normalized_sha256" if case == "other-content" else "contract_json/parse"
        assert msg is not None and want in msg, "ACTUAL=%s" % msg
        assert "changed-t175" not in msg and _T175_DESC_MARK not in msg, "ACTUAL=%s" % msg
        assert _t156_snapshot(t) == before, "ACTUAL=TARGET_CHANGED"

    def test_t175_v6_without_baseline_stops(self, tmp_path):
        """上游 v6 但缺少 manifest 基準 ⇒ 上游名冊不合格 ⇒ SystemExit;target 不變。"""
        claude = _t175_claude(tmp_path / "home", _t175_manifest())
        t = _t156_clean_git_target(tmp_path)
        _t175_isolated(tmp_path, claude, t)
        before = _t156_snapshot(t)
        mod = _load("install_t175_nobase", "install.py")
        _data, msg = _t175_run(mod, t, claude, _t175_upstream_v6(with_baseline=False))
        assert msg is not None and u"上游 HEAD 名冊沒有通過" in msg, "ACTUAL=%s" % msg
        assert _t156_snapshot(t) == before, "ACTUAL=TARGET_CHANGED"

    def test_t175_v6_mismatch_main_zero_write(self, tmp_path, monkeypatch, capsys):
        """走 main:上游 v6、本機 manifest 其他內容不符 ⇒ 停止;target 位元組不變、沒有候選檔(沒有部分更新)。"""
        _t169_home(tmp_path, monkeypatch)
        home_claude = _t169_home_dir(tmp_path)
        (home_claude / "skills" / "synced" / "t169bucket" / "manifest.json").write_bytes(
            _t175_manifest(_T175_T1, desc="changed-t175"))
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_main_bad")
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t175_upstream_v6())
        t = _t169_target(tmp_path, "target-t175")
        _t175_isolated(tmp_path, home_claude, t, cands)
        before = _t156_snapshot(t)
        code, out = _t169_run(mod, t, capsys)
        assert code not in (0, None, mod.EXIT_INVENTORY_PENDING), "ACTUAL=%s" % out
        assert _t156_snapshot(t) == before, "ACTUAL=TARGET_CHANGED"
        assert _t169_candidates(cands) == [], "ACTUAL=CANDIDATE_WRITTEN"

    @pytest.mark.parametrize("up_version", [1, 2])
    def test_t175_v1_v2_candidate_bytes_unchanged_from_base(self, tmp_path, monkeypatch, up_version):
        """上游 v1、v2 ⇒ 候選與本票實作前(41adc03,寫死的預期內容)逐位元組相同;本機有 manifest。"""
        local = _t175_manifest(_T175_T1)
        claude = _t175_claude(tmp_path / "home", local, contracts=("sk", "lcr", "mj"))
        t = _t156_clean_git_target(tmp_path)
        _t175_isolated(tmp_path, claude, t)
        up = _t171_upstream() if up_version == 2 else _t171_upstream(contracts=())
        mod = _load("install_t175_cur_%d" % up_version, "install.py")
        monkeypatch.setattr(mod, "_settings_hook_commands", lambda _root: [_T175_HOOK])
        data, msg = _t175_run(mod, t, claude, up)
        assert msg is None, "ACTUAL=%s" % msg
        assert data == _t175_expected_bytes(t, local, up_version), "ACTUAL=BYTES_DIFFER"
        assert _t171_inv(data)["version"] == up_version

    def test_t175_v2_candidate_never_has_manifest_contract(self, tmp_path):
        """v2 候選永遠不含 manifest 契約:上游 v2 ⇒ manifest 以 sha256 項目登記;上游 v2 夾帶 manifest 契約 ⇒ 停止。"""
        claude = _t175_claude(tmp_path / "home", _t175_manifest())
        t = _t156_clean_git_target(tmp_path)
        _t175_isolated(tmp_path, claude, t)
        mod = _load("install_t175_v2only", "install.py")
        data, msg = _t175_run(mod, t, claude, _t171_upstream(contracts=("sk",)))
        assert msg is None, "ACTUAL=%s" % msg
        inv = _t171_inv(data)
        assert inv["version"] == 2, "ACTUAL=%r" % (inv["version"],)
        e = _t171_by_path(inv).get(_T175_SKM_REL)
        assert e is not None and set(e) == {"path", "sha256", "note"}, "ACTUAL=%r" % (e,)
        assert not any(x.get("contract", {}).get("name") == _T175_SKM for x in inv["entries"])
        smuggled = _t171_upstream(contracts=("sk",))
        smuggled["entries"].append(_t175_skm_entry(_t175_pin(_t175_manifest())))
        data2, msg2 = _t175_run(mod, t, claude, smuggled)
        assert data2 is None and msg2 is not None, "ACTUAL=%s" % msg2

    @pytest.mark.parametrize("scenario", ["same-bytes", "time-only"])
    def test_t175_v6_full_install_then_first_commit(self, tmp_path, monkeypatch, capsys, scenario):
        """上游 v6 的完整安裝。情境 1:本機 manifest 與上游基準整檔相同;情境 2:只有合法時間戳不同。

        兩者都要:安裝完成、安裝後權威判定與探針通過、探針前後 status 一致、不留下攔截帳本;漂移帳受到忽略、
        恰好一筆。裝好之後的第一次一般提交走閘門 ⇒ 放行,去重不追加。"""
        baseline = _t175_manifest()
        local = baseline if scenario == "same-bytes" else _t175_manifest(_T175_T1)
        assert (_t169_sha(local) == _t169_sha(baseline)) is (scenario == "same-bytes")
        assert _t175_pin(local) == _t175_pin(baseline)
        _t169_home(tmp_path, monkeypatch)
        home_claude = _t169_home_dir(tmp_path)
        (home_claude / "skills" / "synced" / "t169bucket" / "manifest.json").write_bytes(local)
        t = _t169_target(tmp_path, "target-t175-full", real_venv=True)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_full_" + scenario.replace("-", "_"))
        _t175_isolated(tmp_path, home_claude, t, cands)
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t175_upstream_v6())
        shots, commits, normalized = [], [], []
        real_snapshot, real_run, real_source = mod._probe_snapshot, mod.run, mod._source_redlight

        def recording_snapshot(target, watched):
            shots.append(real_snapshot(target, watched))
            return shots[-1]

        def recording_run(args, cwd, check=True):
            if list(args[:2]) == ["git", "commit"]:
                commits.append("--no-verify" in args)
            return real_run(args, cwd, check=check)

        def recording_source():
            rl = real_source()
            real_normalize = rl.normalize_skills_manifest

            def normalize(data):
                res, code = real_normalize(data)
                normalized.append((data == local, code is None and res["normalized_sha256"] == _t175_pin(baseline)))
                return res, code
            rl.normalize_skills_manifest = normalize
            return rl
        monkeypatch.setattr(mod, "_probe_snapshot", recording_snapshot)
        monkeypatch.setattr(mod, "run", recording_run)
        monkeypatch.setattr(mod, "_source_redlight", recording_source)
        _t169_run(mod, t, capsys)
        _f, h = _t169_only_candidate(cands)
        capsys.readouterr()
        mod.main(str(t), approve_inventory=h)            # 自我檢查不過 ⇒ SystemExit
        out = capsys.readouterr().out
        # 安裝:候選產生時走到正規化判定,且讀的就是本機這一份。
        assert normalized and set(normalized) == {(True, True)}, "ACTUAL=%r" % (normalized,)
        # 安裝器自己的兩次提交帶 --no-verify(不經閘門);只有探針那一次經過閘門。
        assert commits == [True, True, False], "ACTUAL=%r" % (commits,)
        assert len(shots) == 2 and shots[0] == shots[1], "ACTUAL=%r" % ([s["status"] for s in shots],)
        # 探針只被 R4 擋:synced 已通過(v6 名冊只登記正規化指紋),也沒有走到漂移帳那一步。
        assert u"[R10][enforce] [R4] 鏡像缺少" in out, out
        assert u"未受管入口" not in out and "drift_ledger/" not in out, out
        inv = _t169_json.loads((t / ".agents" / "extension-inventory.json").read_text(encoding="utf-8"))
        assert inv["version"] == 6, "ACTUAL=%r" % (inv["version"],)
        assert list((t / ".dev").glob("intercepts-*.jsonl")) == []
        # 安裝後權威判定(install.verify 直接跑 gate.py --pre-commit)通過,並寫下一筆漂移紀錄:閘門端也走到正規化放行。
        ledger = t / ".dev" / "synced-drift.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1, "ACTUAL=%r" % (lines,)
        rec = _t169_json.loads(lines[0])
        assert rec["sha256"] == _t169_sha(local) and rec["normalized_sha256"] == _t175_pin(baseline), rec
        status = real_run(["git", "status", "--porcelain=v1", "--untracked-files=all"], str(t))[1]
        assert "synced-drift" not in status, "ACTUAL=%s" % status

        # 裝好之後的第一次一般提交(真的 git commit、真的 hook)⇒ 放行,去重不追加。
        rc, first = real_run(["git", "commit", "--allow-empty", "-q", "-m", "t175 first"], str(t), check=False)
        assert rc == 0, "ACTUAL=%s" % first
        assert ledger.read_text(encoding="utf-8").splitlines() == lines

    def test_t175_rollback_with_tracked_gitignore_reports_the_real_reason(self, tmp_path, monkeypatch, capsys):
        """與 version 6 無關:上游 v2、目標原本就有受追蹤的 .gitignore,第一次提交之前因既有的名冊重驗而停止
        ⇒ 自動復原不得誤報「復原後與開始前不一致」,顯示的是真正的停止原因。"""
        _t169_home(tmp_path, monkeypatch)
        bucket = _t169_home_dir(tmp_path) / "skills" / "synced" / "t169bucket"
        (bucket / ".last-complete-round").write_bytes(_T171_SK)
        t = _t169_target(tmp_path, "target-t175-rollback")
        (t / ".gitignore").write_bytes(b"keep-me/\n")
        _t156_git(t, "add", ".gitignore")
        _t156_git(t, "commit", "-q", "-m", "t175 tracked gitignore")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_rollback_v2")
        _t175_isolated(tmp_path, bucket, t, cands)
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t171_upstream(contracts=("sk",)))
        _t169_run(mod, t, capsys)
        _f, h = _t169_only_candidate(cands)
        assert _t171_inv(_f.read_bytes())["version"] == 2
        real_policy = mod.write_extension_policy

        def policy_then_user_layer_changes(*args, **kwargs):
            result = real_policy(*args, **kwargs)
            (bucket / "SKILL.md").write_bytes(b"# changed after approval\n")
            return result
        monkeypatch.setattr(mod, "write_extension_policy", policy_then_user_layer_changes)
        before = _t175_state(t)
        code, out = _t169_run(mod, t, capsys, approve_inventory=h)
        assert u"復原後與開始前不一致" not in out and u"未恢復" not in out, "ACTUAL=%s" % out
        assert code == mod.EXIT_REVERIFY_ROLLED_BACK, "ACTUAL=%s" % out
        assert u"第一個 commit 前依現況重算的 hash 與核准值不一致" in out, "ACTUAL=%s" % out
        assert _t175_state(t) == before, "ACTUAL=TARGET_CHANGED"

    # 目標 repo 在安裝前就讓帳本路徑不受保護的幾種佈置:{相對路徑: 內容},以及 git 查詢失敗的兩種。
    _T175_UNPROTECTED = [
        ("nested-negation", {".dev/.gitignore": b"!synced-drift.jsonl\n"}, None, u"未被忽略"),
        ("line-then-negation", {".gitignore": b"keep-me/\n/.dev/synced-drift.jsonl\n!/.dev/synced-drift.jsonl\n"},
         None, u"未被忽略"),
        ("tracked", {".gitignore": b"keep-me/\n", ".dev/synced-drift.jsonl": b'{"t175": "tracked"}\n'},
         None, u"已受 Git 追蹤"),
        ("query-timeout", {".gitignore": b"keep-me/\n"}, "timeout", u"無法確認"),
        ("query-error", {".gitignore": b"keep-me/\n"}, "error", u"無法確認"),
    ]

    @pytest.mark.parametrize("case, files, failure, why", _T175_UNPROTECTED, ids=[c[0] for c in _T175_UNPROTECTED])
    def test_t175_v6_unprotected_ledger_stops_before_first_commit(self, tmp_path, monkeypatch, capsys,
                                                                  case, files, failure, why):
        """v6、帳本路徑未受保護(否定樣式 / 已受追蹤 / 查詢失敗)⇒ 第一次提交之前停止;自動復原後四項逐項核對。"""
        import subprocess as _sp
        _t169_home(tmp_path, monkeypatch)
        home_claude = _t169_home_dir(tmp_path)
        (home_claude / "skills" / "synced" / "t169bucket" / "manifest.json").write_bytes(_t175_manifest(_T175_T1))
        t = _t169_target(tmp_path, "target-t175-unprotected", real_venv=True)
        for rel, data in files.items():
            path = t.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            _t156_git(t, "add", "-f", rel)
        # 不在安裝器寫入紀錄內的既有內容:受追蹤的檔、被忽略的檔、空資料夾(git 看不到)。
        (t / "notes").mkdir()
        (t / "notes" / "keep.txt").write_bytes(b"t175 tracked, never written by the installer\n")
        _t156_git(t, "add", "notes/keep.txt")
        with open(str(t / ".git" / "info" / "exclude"), "a", encoding="utf-8", newline="\n") as f:
            f.write("/t175-ignored/\n")
        (t / "t175-ignored" / "empty").mkdir(parents=True)
        (t / "t175-ignored" / "local.bin").write_bytes(b"t175 ignored\x00\n")
        (t / "t175-empty-dir").mkdir()
        _t156_git(t, "commit", "-q", "-m", "t175 existing files")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_unprotected_" + case.replace("-", "_"))
        _t175_isolated(tmp_path, home_claude, t, cands)
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t175_upstream_v6())
        if failure is not None:
            def broken(_args, _target):
                if failure == "timeout":
                    raise _sp.TimeoutExpired(cmd="git", timeout=1)
                return _sp.CompletedProcess(args=["git"], returncode=128, stdout=b"", stderr=b"fatal")
            monkeypatch.setattr(mod, "_ledger_git", broken, raising=False)
        commits, real_run = [], mod.run

        def recording_run(args, cwd, check=True):
            if list(args[:2]) == ["git", "commit"]:
                commits.append(list(args))
            return real_run(args, cwd, check=check)
        monkeypatch.setattr(mod, "run", recording_run)
        _t169_run(mod, t, capsys)
        _f, h = _t169_only_candidate(cands)
        before = _t175_state(t)
        code, out = _t169_run(mod, t, capsys, approve_inventory=h)
        after = _t175_state(t)
        assert commits == [], "ACTUAL=%r" % (commits,)
        # 顯示的是各情境真正的停止原因(完整字句),不是「未恢復」。
        shown = {u"未被忽略": u"未被忽略(目標另有規則使安裝器加入的忽略樣式不生效)", u"已受 Git 追蹤": u"已受 Git 追蹤",
                 u"無法確認": u"無法確認是否未受追蹤且受到忽略"}[why]
        assert code == (u"[安裝/漂移帳] .dev/synced-drift.jsonl %s —— version 6 名冊需要這個路徑未受 Git 追蹤且受到忽略"
                        u"(/.dev/synced-drift.jsonl);在第一個安裝 commit 之前停止。" % shown), "ACTUAL=%s" % out
        assert u"未恢復" not in out and u"復原後與開始前不一致" not in out, "ACTUAL=%s" % out
        assert u"下游已復原到安裝前狀態並逐項驗證過" in out, "ACTUAL=%s" % out
        for rel in ("app.txt", "notes/keep.txt", "t175-ignored/local.bin", "t175-ignored/empty", "t175-empty-dir"):
            assert rel in before["tree"], rel
        assert after["head"] == before["head"], "ACTUAL=HEAD_CHANGED"
        assert after["index"] == before["index"], "ACTUAL=INDEX_CHANGED"
        assert after["status"] == before["status"], "ACTUAL=%r" % (after["status"],)
        changed = sorted(p for p in set(before["tree"]) | set(after["tree"])
                         if before["tree"].get(p) != after["tree"].get(p))
        assert changed == [], "ACTUAL=%r" % (changed,)

    @pytest.mark.parametrize("up_version, preset", [(1, False), (2, False), (2, True)],
                             ids=["v1", "v2", "v2-line-already-there"])
    def test_t175_old_versions_install_only_adds_the_ignore_line(self, tmp_path, monkeypatch, capsys,
                                                                 up_version, preset):
        """上游 v1、v2 的完整安裝:照舊完成、不做帳本確認;忽略清單只多那一行。已有相同一行 ⇒ 只出現一次。

        預期的框架段取自 41adc03 的 install.py:114 與 :289-292 字面,加上本票新增的一行。"""
        line = "/.dev/synced-drift.jsonl"
        _t169_home(tmp_path, monkeypatch)
        bucket = _t169_home_dir(tmp_path) / "skills" / "synced" / "t169bucket"
        (bucket / "manifest.json").write_bytes(_t175_manifest(_T175_T1))
        (bucket / ".last-complete-round").write_bytes(_T171_SK)
        t = _t169_target(tmp_path, "target-t175-old", real_venv=True)
        existing = "keep-me/\n" + (line + "\n" if preset else "")
        (t / ".gitignore").write_bytes(existing.encode("utf-8"))
        _t156_git(t, "add", ".gitignore")
        _t156_git(t, "commit", "-q", "-m", "t175 gitignore")
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_old_%d_%d" % (up_version, preset))
        _t175_isolated(tmp_path, t, cands)
        up = _t171_upstream(contracts=("sk",) if up_version == 2 else ())
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: up)
        queries = []
        monkeypatch.setattr(mod, "_ledger_git", lambda *a: queries.append(a), raising=False)
        _t169_run(mod, t, capsys)
        _f, h = _t169_only_candidate(cands)
        mod.main(str(t), approve_inventory=h)
        capsys.readouterr()
        inv = _t169_json.loads((t / ".agents" / "extension-inventory.json").read_text(encoding="utf-8"))
        assert inv["version"] == up_version, "ACTUAL=%r" % (inv["version"],)
        assert queries == [], "ACTUAL=%r" % (queries,)
        assert not (t / ".dev" / "synced-drift.jsonl").exists()
        got = (t / ".gitignore").read_bytes().decode("utf-8")
        framework = (u"# 六站閘門會產生的東西(鏡像目錄由 skills 工具重建)\n"
                     u"__pycache__/\n.cache/\n/.claude/skills/\n/skills/\n.venv-gates/\n")
        assert got.startswith(existing + framework + ("" if preset else line + "\n")), "ACTUAL=%s" % got
        assert got.splitlines().count(line) == 1, "ACTUAL=%s" % got
        assert ".dev/" not in got.splitlines() and "/.dev/" not in got.splitlines(), "ACTUAL=%s" % got

    @pytest.mark.parametrize("existing_version", [1, 2])
    def test_t175_existing_downstream_inventory_not_rewritten(self, tmp_path, monkeypatch, capsys, existing_version):
        """下游已有 v1 或 v2 名冊 ⇒ 安裝停止,該檔位元組不變、不會被改寫為 v6。"""
        _t169_home(tmp_path, monkeypatch)
        mod, cands = _t169_mod(tmp_path, monkeypatch, "t175_existing_%d" % existing_version)
        monkeypatch.setattr(mod, "upstream_inventory_head", lambda root=None: _t175_upstream_v6())
        t = _t169_target(tmp_path, "target-t175-existing")
        existing = _t171_upstream(contracts=("sk",) if existing_version == 2 else ())
        (t / ".agents").mkdir()
        inv_path = t / ".agents" / "extension-inventory.json"
        inv_path.write_text(_t169_json.dumps(existing), encoding="utf-8")
        _t156_git(t, "add", ".agents/extension-inventory.json")
        _t156_git(t, "commit", "-q", "-m", "t175 existing inventory")
        _t175_isolated(tmp_path, t, cands)
        before = inv_path.read_bytes()
        code, out = _t169_run(mod, t, capsys)
        assert code not in (0, None), "ACTUAL=%s" % out
        assert inv_path.read_bytes() == before, "ACTUAL=INVENTORY_CHANGED"
        assert _t169_json.loads(before.decode("utf-8"))["version"] == existing_version
