# 票 174：R10 synced 市集契約 v2 —— 名冊可登記多個已核准市集

狀態：已開票（規格已核准；未授權實作，站牌由 Jeff 本人切）
撰寫：裁決助手 2026-12-04；依據：C:\specs\lifeapp\20261204T143701Z-agent-gates-r10-multimarket-recon.md

## 1. 背景

- 使用者層 plugins synced 的 `.marketplaces.json` 現在 rows 有 2 筆：第 0 筆是 2026-10-10 核准的 Anthropic Directory（id 指紋 41e3…1e70），第 1 筆 display_name 為 "Claude Science"（LifeApp 第 16、17 輪唯讀診斷）。
- 契約 `synced-marketplaces-v1`（票 149 契約 v3 第 3 節 :317「rows 剛好 1 筆」、第 8 節 :361「2 筆 ⇒ 擋」；T149-4 封存表 §C）因此回 `contract_rows_count/rows`，R10 fail-closed，LifeApp 與（推讀）本 repo 的 commit 都被擋。
- 名冊沒有可修正此錯誤的欄位；預期值寫死在程式與封存契約。

## 2. 裁決（裁決助手記錄，非 Jeff 逐字原話）

- 2026-12-04 美東約 09:25：開守衛票，讓名冊可登記多個已核准市集。
- 2026-12-04 美東約 09:45：採「新增第 2 版契約，舊版不動」—— v1 的程式、封存表、測試、文件條文一律不改；比照票 149 :563 先例（以新增核准擴充、不回改封存表）。
- 沿用既有限制：不放寬 R10；名冊項目外層欄位維持 `path`／`contract`／`note` 三鍵；不自動核准；每次登記仍由 Jeff 對具體值逐批核准。
- ⚠ 開工前須 Jeff 明確核准（本規格不代替）：v2 在 `contract.pins` 內層新增 `rows` 陣列與每筆 5 鍵。票 165 :40「不新增名冊欄位」原文範圍標「本票名冊更新流程」（:29），對 pins 內層形狀「未明定」；10/9 先例只支持「保留原封存表、以新增方式擴充」，不能據此認定新 pins 形狀已獲核准。
- 2026-12-04 美東約 09:52：Jeff 核准本規格（Codex 第 3 版 PASS）與 v2 pins 內層新形狀，同意開票；已知限制一併接受。

## 3. 範圍

### 3.1 新契約名稱與路徑
- 新增契約名 `synced-marketplaces-v2`，合法邏輯路徑與 v1 相同：`plugins/<bucket>/.marketplaces.json`。
- 名冊同一路徑只能有一筆（既有 path 唯一規則），所以一份名冊對這個檔只會用 v1 或 v2 其中之一。
- v1 完全保留：仍可被使用、仍照原條文檢查。

### 3.2 v2 的 pins 形狀（名冊 `contract.pins`）
- pins 恰為 `{"rows": [...]}`，`rows` 為陣列，長度 1～8。
- 每個元素恰好 5 鍵：`id_sha256`、`name`、`display_name`、`scope`、`source`。
  - `id_sha256`：64 位小寫 hex；同一份 pins 內兩筆的 `id_sha256` 不得相同（重複 ID 指紋）。
  - 名冊 JSON 的重複鍵（含 v2 pins 內的重複 `rows` 鍵、某筆的重複 `id_sha256` 鍵）：**本票不改名冊載入方式**。現行名冊載入用一般 `json.loads`，同名鍵在 `_inventory_check` 之前就被後值覆蓋，`_inventory_check` 看不到也無從拒絕；v1 項目同樣如此。為保留 v1 既有行為，本票不承諾拒絕名冊內的重複 JSON 鍵，列為已知限制（§7），補償是每次名冊變更都由 Jeff 逐批核准 diff。
  - 為讓行為明確，AC-1 加一組「現況特性測試」：從原始 JSON 文字載入含重複 `rows` 鍵、含某筆重複 `id_sha256` 鍵的名冊，斷言結果等於「後值覆蓋後」那份名冊的判定（不新增拒絕代碼）。若日後要改成拒絕，另開票並同時處理 v1。
  - `name`、`display_name`、`scope`、`source`：字串，長度 1～128，只允許 ASCII 可列印字元（0x20～0x7E）。
- 任何缺鍵、多鍵、型別錯、重複、長度越界 ⇒ 名冊損壞 `inventory_schema/contract.pins`（fail-closed）。

### 3.3 v2 對磁碟檔的檢查
- 讀檔程序、編碼、JSON 解析、重複鍵、最上層三鍵 `etag`／`rows`／`parserVersion`、`parserVersion == 1002`、`etag` 格式：與 v1 相同。
- 讀檔上限：v2 為 4096 bytes（v1 維持 1024）。
- `rows` 必須是陣列，筆數必須等於 pins 的 rows 筆數；不等 ⇒ `contract_rows_count/rows`。
- 每一筆 row：
  - 必須是物件、無重複鍵、鍵恰為 `name`、`display_name`、`scope`、`source`、`id`、`updated_at`；
  - `id` 為字串、以 `marketplace_` 開頭；sha256(id 的 UTF-8 bytes，surrogatepass) 必須等於 pins 中某一筆的 `id_sha256`，找不到 ⇒ `contract_pin/rows[i].id`；
  - 同一個 id 指紋在檔案中出現第二次 ⇒ `contract_duplicate_id/rows[i].id`；
  - 對上的那一筆 pins：`name`、`display_name`、`scope` 逐字相等，`source` 必須是物件且恰一鍵 `source`、其值逐字等於 pins 的 `source`；不符 ⇒ `contract_value/rows[i].<欄位>`；
  - `updated_at` 格式與 v1 相同。
- 檔案 rows 與 pins rows 必須一一對應（集合完全相同、順序不限）：多一筆、少一筆、換掉一筆、改名都擋。
- 原因代碼仍是恰好 `{"category", "field"}`，不含任何值；欄位名用 `rows[i].*`（i 為檔案中的位置，十進位）。

### 3.5 v2 失敗代碼封存表（檢查順序由上而下，遇第一個失敗即回）
| 情況 | category | field |
|---|---|---|
| 檔案超過 4096 bytes 或讀檔程序失敗 | 沿用 v1 的 `contract_read` 各代碼 | 沿用 v1 |
| 編碼、JSON、最上層型別／重複鍵／三鍵、parserVersion | 沿用 v1 | 沿用 v1（`$`、`parserVersion`…）|
| `rows` 不是陣列 | `contract_type` | `rows` |
| 檔案筆數 ≠ pins 筆數 | `contract_rows_count` | `rows` |
| 第 i 筆不是物件 | `contract_type` | `rows[i]` |
| 第 i 筆有重複 JSON 鍵 | `contract_duplicate_key` | `rows[i]` |
| 第 i 筆鍵不是那 6 個（缺鍵或多鍵）| `contract_keys` | `rows[i]` |
| 第 i 筆 `id` 不是字串 | `contract_type` | `rows[i].id` |
| 第 i 筆 `id` 不以 `marketplace_` 開頭 | `contract_format` | `rows[i].id` |
| 第 i 筆 id 指紋不在 pins | `contract_pin` | `rows[i].id` |
| 第 i 筆 id 指紋與前面某筆相同（重複 ID 指紋）| `contract_duplicate_id` | `rows[i].id` |
| 第 i 筆 `name`／`display_name`／`scope` 不是字串 | `contract_type` | `rows[i].<欄位>` |
| 第 i 筆 `name`／`display_name`／`scope` 與對上的 pins 值不同 | `contract_value` | `rows[i].<欄位>` |
| 第 i 筆 `source` 不是物件 | `contract_type` | `rows[i].source` |
| 第 i 筆 `source` 有重複 JSON 鍵 | `contract_duplicate_key` | `rows[i].source` |
| 第 i 筆 `source` 鍵不是恰一個 `source` | `contract_keys` | `rows[i].source` |
| 第 i 筆 `source.source` 不是字串 | `contract_type` | `rows[i].source.source` |
| 第 i 筆 `source.source` 與 pins 的 `source` 不同 | `contract_value` | `rows[i].source.source` |
| 第 i 筆 `updated_at` 不是字串 | `contract_type` | `rows[i].updated_at` |
| 第 i 筆 `updated_at` 格式錯 | `contract_format` | `rows[i].updated_at` |
| etag 型別／格式（全部 rows 通過後）| 沿用 v1 | `etag` |
- `contract_duplicate_id` 是 v2 新增類別；其餘類別沿用 v1。v1 的代碼與欄位名一字不改。

### 3.6 名冊層級
- 同一份名冊對同一路徑同時登記 v1 與 v2 ⇒ 由既有 path 唯一規則擋為 `inventory_schema/path`（AC 驗證）。
- `EXT_CONTRACT_PATHS` 允許兩個契約名稱對應同一路徑；`_contract_pins_ok`、`synced_contract_check` 的分派、`_EXT_CONTRACT_CAPS` 都要新增 v2 分支，未知名稱仍一律 False／擋。

### 3.4 installer 承接（票 171 路徑）
- `_carry_contracts` 對 v2 項目與 v1 相同處理，兩種情況分開：
  - 本機本輪沒觀測到該路徑 ⇒ 略過（不承接、不中止），照現行行為；
  - 已觀測到但無法解析或 v2 驗證失敗 ⇒ SystemExit、下游零寫入。
- 承接結果以 `contract.name` 相同、`pins` 的結構與值相等為準（installer 會重組 JSON，不要求文字逐字相同）。
- 下游名冊候選仍需 Jeff 核准，不因承接而自動核准。

## 4. 不在範圍
- v1 的任何改動（程式、封存表、測試、契約 v3 條文）。
- `.last-complete-round` 兩個契約、`manifest.json` 是否改契約式（票 165 C1）。
- 自動核准、自動登記、讀使用者層除驗證所需以外的內容。
- 其他下游（影音、量化）的名冊遷移：只列為後續，各自另裁。

## 5. 驗收條件（紅燈先行；新封存表寫於任何 pytest 執行前，比照 T149-4）
- AC-1 名冊 schema：合法 v2 pins 通過（1 筆、8 筆兩個邊界都通過）；缺鍵／多鍵／rows 為空／9 筆／id_sha256 非小寫 hex／兩筆 id_sha256 值相同／字串為空、129 字元或含非 ASCII 可列印字元 ⇒ `inventory_schema/contract.pins`。另含 §3.2 的現況特性測試：從原始 JSON 文字經實際名冊載入入口讀入，pins 有重複 `rows` 鍵、某筆有重複 `id_sha256` 鍵時，判定等於後值覆蓋後的結果。
- AC-2 名冊層級：v2 只能掛在 `plugins/<bucket>/.marketplaces.json`，掛到其他路徑 ⇒ `inventory_schema/contract.path`；同一名冊同時登記 v1 與 v2 於同一路徑 ⇒ `inventory_schema/path`；未知契約名仍擋。
- AC-3 正對照：2 筆檔與 2 筆 pins 一一對應（含順序相反）⇒ 通過；1 筆、8 筆各一個正對照；檔案恰 4096 bytes ⇒ 通過。
- AC-4 反對照：§3.5 表中每一列各至少一個測試，逐字核對 category 與 field（含 4097 bytes ⇒ size_cap、檔案多 1 筆、少 1 筆）。
- AC-5 入口：至少一組正、反對照經由 `synced_contract_check("synced-marketplaces-v2", …)` 入口跑，不只測內部函式。
- AC-6 v1 不變：`tests/test_synced_contract_149.py` 24 個測試與其他 v1 相關測試不改、全部照舊通過（含 item08「2 筆 ⇒ 擋」）。
- AC-7 installer：(a) 上游名冊為 v2、本機檔符合 ⇒ 承接成功、`contract.name` 相同且 `pins` 結構與值相等；(b) 本機本輪沒觀測到該路徑 ⇒ 略過、不中止；(c) 觀測到但不符 v2 ⇒ SystemExit、下游零寫入。
- AC-8 不帶值：用帶可辨識字串的反例（例如 name、id、etag 內含特定標記字），確認所有 v2 失敗代碼與錯誤訊息都不含該標記，只有類別與欄位名。

## 6. 推出順序（各步另行授權）
1. 本規格經 Codex 審、Jeff 核准 → 開票（取實際票號、站牌由 Jeff 切）。
2. 紅燈：先寫 v2 封存表與測試，跑出合格紅燈。
3. 實作 redlight.py（與 install.py 如需要）→ 綠燈、全套測試。
4. 登記值查證：唯讀腳本讀 `.marketplaces.json`，只印每筆的 id 指紋與 name／display_name／scope／source.source（不印 id 原文、etag、時間），Jeff 逐字核准。
5. 上游提交前停點（唯讀查證，任一不符或無法確認 ⇒ 停在提交前，另案請 Jeff 核准推出方式）：
   - 實際 pre-commit hook 載入的是哪一份 gate.py／redlight.py（工作樹、暫存區或其他）；
   - R10 比對用的名冊取自哪個版本（工作樹、暫存區或 HEAD）；
   - 暫存區名冊把 v1 換成 v2 這個修改，能否通過現行政策檔檢查（policy-only／候選 policy 驗證）。
   通過後才做上游 commit：同一筆內含 redlight 改動、測試、本 repo 名冊把 v1 項目換成 v2 項目（Jeff 核准值）。
6. push（Jeff 當次明說）。
7. LifeApp 停點：同步守衛到 LifeApp（sync 或 installer 路徑另查）後，先唯讀確認 LifeApp 實際生效的守衛已支援 v2（同第 5 步三項），確認後才把 LifeApp 名冊 v1 換 v2、重登那 11 筆指紋，再提交 LifeApp slice20 票 03。

## 7. 已知風險
- 名冊 JSON 的重複鍵不會被拒絕（後值覆蓋，v1 現況相同）；靠 Jeff 逐批核准名冊 diff 補償。
- Anthropic 之後再加市集：仍會擋，直到 Jeff 核准新增那一筆（這是設計目的；只是不需再改程式）。
- 上限 4096 bytes 與 8 筆是預估值；實際每筆長度未量，超過時會報 size_cap。
- 本 repo 目前另有未提交的 `.dev/gate-exemptions.jsonl` 修改與 1 個未推 commit（偵察照錄），本票不處理，開工前需先釐清。

## 8. 增補（2026-12-05）：plugins「上次同步紀錄檔」契約 v2 —— 允許 UUID 後接尾段

狀態：已核准（2026-12-05 美東約 09:00 Jeff 核准，Codex 第 3 版 PASS）；實作依 §8.7 逐步另行授權
撰寫：裁決助手 2026-12-05；依據：C:\specs\lifeapp\20261205T125440Z-agent-gates-t174-commit-r3.md、C:\specs\lifeapp\20261205T131115Z-agent-gates-t174-synced-diag.md、C:\specs\lifeapp\20261205T132244Z-agent-gates-t174-lcr-recon.md

### 8.0 與第 1～7 節的關係
- 本節授權本票範圍**新增**契約 `synced-last-round-v2`（只此一項），作為第 4 節「不在範圍：`.last-complete-round` 兩個契約」的例外。
- 兩個既有契約 `synced-last-round-v1`、`synced-skills-last-round-v1` 仍不在範圍：程式、封存表、測試、文件條文一字不改。
- 第 1～7 節原文一字不改；本節只追加。第 6 節第 5 步以後的提交安排由 §8.7 取代，其餘以第 1～7 節為準。

### 8.1 背景
- 本票第一筆 commit（只含名冊）第三次重試被 R10 擋下：「未受管入口：synced（額外 4 / 缺少 0 / 內容不符 38；contract_read/size_cap）」。
- 唯讀診斷（DIAG_COMPLETE）：38＝skills 內建技能雜湊不符 37＋契約失敗 1；另有 4 個新檔。失敗的契約是 `synced-last-round-v1`（`plugins/<bucket>/.last-complete-round`），守衛看到 53 bytes，讀檔上限 37。
- 唯讀偵察（RECON_COMPLETE）：該檔 53 bytes、全 ASCII；前 37 bytes 仍符合 v1 內容規則（小寫 UUIDv4＋一個空白）；之後多 16 bytes 尾段，形狀「aaaaaaaaa-aaaaaa」，無逗號、無換行；整檔套 `synced-skills-last-round-v1`（票 151）的內容規則 ⇒ 通過；未超過該規則的上限 1024。
- v1 規則要求「恰 37 bytes」，寫死在程式與封存表；名冊沒有可修正的欄位。不處理則 R10 fail-closed，本票無法提交。

### 8.2 裁決（裁決助手記錄，非 Jeff 逐字原話）
- 2026-12-05 美東約 08:20：先唯讀偵察這個檔的新格式（只印形狀，不印值）。
- 2026-12-05 美東約 08:35：採「新增第 2 版契約，舊版不動」，沿用 skills 那份紀錄檔的內容規則。
- 2026-12-05 美東約 08:50：原擬另開新票；因 R3（紅燈紀錄的 impl_hash 必須等於 HEAD 內容）在本票未提交前無法為新票產生合格紅燈，而本票又需此修改才能提交，改為**併入本票**。本票既有紅燈（impl_hash＝HEAD 內容 de45…720b）仍是 R3 的合格紀錄；本增補的新測試另跑一次「實作前失敗」作為證據（記入報告；它的 impl_hash 對應未提交工作樹，不作 R3 合格紀錄）。
- 2026-12-05 美東約 09:00：Jeff 核准本增補（Codex 第 3 版 PASS），進 §8.7 第 1～2 步（追加本節、先寫測試並跑出實作前失敗證據）。
- 沿用本票既有限制：不放寬 R10；名冊項目外層欄位維持 `path`／`contract`／`note` 三鍵；不自動核准；每次登記仍由 Jeff 對具體值逐批核准。

### 8.3 範圍
- 新增契約名 `synced-last-round-v2`，合法邏輯路徑與 v1 相同：`plugins/<bucket>/.last-complete-round`。名冊同一路徑只能有一筆（既有 path 唯一規則）。v1 完全保留，仍照原條文檢查（恰 37 bytes）。
- pins 恰為 `{}`（與 v1、`synced-skills-last-round-v1` 相同）；其他任何形狀 ⇒ `inventory_schema/contract.pins`。
- 讀檔程序與 v1 相同（同一個 `_contract_read`，含檔案身分核對）；讀檔上限 1024 bytes（v1 維持 37）。
- 內容檢查與 `synced-skills-last-round-v1` 完全相同（直接呼叫同一個內容檢查函式 `_check_skills_last_round`，不另寫一套）。
- `EXT_CONTRACT_PATHS`、`_EXT_CONTRACT_CAPS`、`_contract_pins_ok`、`synced_contract_check` 的分派都新增 v2 分支；未知名稱仍一律 False／擋。
- installer `_carry_contracts` 對 v2 項目與 v1 相同處理：本機本輪沒觀測到該路徑 ⇒ 略過；已觀測到但實際路徑解析不了或 v2 驗證失敗 ⇒ SystemExit、下游零寫入。下游名冊候選仍需 Jeff 核准。

### 8.4 v2 失敗代碼封存表（檢查順序由上而下，遇第一個失敗即回）
| 情況 | category | field |
|---|---|---|
| 讀檔程序失敗或檔案超過 1024 bytes（不存在、連結、reparse、非一般檔、各步 stat 錯、讀檔錯、身分不一致、超過上限；彼此順序完全沿用 `_contract_read` 的 S0→S1→讀取→S2→S3）| `contract_read` | 沿用 v1（`missing`、`S0_link`、`size_cap`…）|
| 長度 < 37 | `contract_format` | `size` |
| 前 36 bytes 含非 ASCII | `contract_encoding` | `ascii` |
| 第 37 byte 不是空白 | `contract_format` | `trailer` |
| 前 36 字不是 UUID 形狀 | `contract_format` | `uuid` |
| UUID 含大寫 | `contract_format` | `uuid_case` |
| UUID 版本位不是 4 | `contract_format` | `uuid_version` |
| UUID 變體位不是 8/9/a/b | `contract_format` | `uuid_variant` |
| 尾段含不允許的 byte（含非 ASCII、換行、空白）| `contract_format` | `tail` |
- 全部類別與欄位沿用既有代碼；不新增類別。v1 與 `synced-skills-last-round-v1` 的代碼與欄位名一字不改。

### 8.5 不在範圍
- v1、`synced-skills-last-round-v1`、`synced-marketplaces-v1`／`-v2` 的任何改動（程式、封存表、本票第 1～7 節已寫的測試、文件條文）。
- 自動核准、自動登記、讀使用者層除驗證所需以外的內容。
- 其他下游（LifeApp、影音、量化）的名冊遷移：只列為後續，各自另裁。

### 8.6 驗收條件（新測試先寫、先跑出失敗證據，再寫實作）
- AC-9 名冊 schema 與層級：v2 pins 為 `{}` 通過；非空物件、非物件 ⇒ `inventory_schema/contract.pins`；v2 掛到其他路徑 ⇒ `inventory_schema/contract.path`；同一名冊同時登記 v1 與 v2 於同一路徑 ⇒ `inventory_schema/path`；未知契約名仍擋。
- AC-10 正對照（全部經 `synced_contract_check("synced-last-round-v2", …)` 入口）：恰 37 bytes（空尾段）通過；UUID＋空白＋16 字尾段（形狀同偵察結果，用假值）通過；含逗號清單的尾段通過；檔案恰 1024 bytes 通過。
- AC-11 反對照（全部經 `synced_contract_check("synced-last-round-v2", …)` 入口）：§8.4 表每一列各至少一個測試，逐字核對 category 與 field；讀檔程序至少兩個 —— 1025 bytes ⇒ `contract_read/size_cap`、檔案不存在 ⇒ `contract_read/missing`。
- AC-12 v1 不變：同一份 53 bytes 假檔經 `synced_contract_check("synced-last-round-v1", …)` 仍回 `contract_read/size_cap`；`tests/test_synced_contract_149.py`、票 151 與本票第 1～7 節的既有測試不改、全部照舊通過。
- AC-13 installer：(a) 上游名冊為 v2、本機檔符合 ⇒ 承接成功、`contract.name` 相同、pins 為 `{}`；(b) 本機本輪沒觀測到該路徑 ⇒ 略過、不中止；(c) 已觀測到但實際路徑解析不了 ⇒ SystemExit、下游零寫入；(d) 已觀測到但不符 v2 ⇒ SystemExit、下游零寫入。
- AC-14 不帶值：用帶可辨識標記的反例（UUID 與尾段內含特定標記字），確認 `synced_contract_check` 回傳的代碼與 installer 的 SystemExit 訊息都不含該標記。

### 8.7 推出順序（各步另行授權；取代第 6 節第 5 步以後的提交安排）
1. 本增補經 Codex 審、Jeff 核准 → 追加到本票票檔（本票檔目前未追蹤，只追加本節，第 1～7 節一字不改）。
2. 新測試：在本票未提交的工作樹之上加 AC-9～AC-14 的測試（不改第 1～7 節已寫的測試），先跑出「實作前失敗」證據。
3. 實作 redlight.py（與 install.py 如需要）→ 新測試綠燈、全套測試綠燈。
4. 登記值查證（唯讀，另行授權）：從**已暫存、已核准**的本票名冊（含市集 v2 兩筆，值不動）出發，用守衛自己的函式產出候選 —— (a) plugins `.last-complete-round` 項目由 v1 換成 v2（pins `{}`）；(b) skills 37 個雜湊不符檔的新指紋與 4 個新檔。只印邏輯路徑與完整指紋，Jeff 逐批核准。這是提交的前置條件。
5. 上游提交前停點（唯讀查證，任一不符或無法確認 ⇒ 停在提交前）：逐項確認實際候選名冊能通過 policy-only 的現場比對；實際 hook 載入的守衛版本；後續程式提交時 R10 讀的是哪個 HEAD 的名冊；R3 以本票既有紅燈（impl_hash＝HEAD 內容）放行。推出方式（幾筆 commit、各筆內容）另案請 Jeff 核准。
6. 本機提交：Jeff 核准推出方式後，才依該指令逐筆執行。每一筆都必須通過守衛（不得 --no-verify、不得繞過），並核對落地內容（新 commit 的父節點、檔案清單、blob 與核准值相同、status 符合預期）。任一筆被擋或證據不足 ⇒ 停手，不重試、不改寫。
7. push：全部本機提交成功並核對後，才另案向 Jeff 取得 push 授權（Jeff 當次明說）。
8. LifeApp 停點：同步守衛後先唯讀確認生效版本已支援兩個 v2，才遷移 LifeApp 名冊並重登指紋。

### 8.8 已知風險
- 尾段只驗字元集合，不驗內容意義；之後 Anthropic 再改這個檔的格式（例如加換行、改分隔符號）仍會擋，需另開票。
- 上限 1024 bytes 沿用 skills 那份，未量測未來實際長度。
- skills 內建技能隨 App 更新而變動，名冊需要定期重新登記；本增補不處理這個頻率問題（屬安全開發環境那條線）。
- 本增補的新測試沒有 R3 意義上的合格紅燈（impl_hash 對應未提交工作樹）；「先失敗再實作」只靠報告證據，R3 放行依據是本票原紅燈。
