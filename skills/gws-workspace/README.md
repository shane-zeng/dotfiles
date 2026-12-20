# gws-workspace

透過本機 `gwscli` CLI 使用 Google Workspace：查詢 Gmail、Drive、Docs、Sheets、Slides、Calendar、Chat 與 Tasks，經確認後也能寫入（例如編輯簡報）。

## 核心原則與流程

- **沙盒外執行**：`gwscli` 及其腳本需讀取 macOS keyring 並連線 Google 服務，必須在沙盒外執行。
- **能力看實際授權**：先以 `gwscli auth status` 取得已授權 scope，再用 `gwscli schema <method>` 對照該方法接受的 scope；不預設唯讀或可寫。補授權由使用者自行重新登入，並提醒勾選既有 scope。
- **寫入流程**：查詢不代表授權寫入。寫入前顯示完整指令與內容、取得確認、先跑 `--dry-run`，執行後讀回驗證；寄信、分享、刪除每次單獨確認，回信優先存草稿。
- **敏感資訊**：解碼後的信件內文不寫入磁碟，cookie、session 與 token 一律遮罩。
- **探索優先**：沒寫到的 API 用 `gwscli <service> --help` 與 `gwscli schema` 查，不憑記憶猜參數。

## 檔案說明

- [SKILL.md](SKILL.md)：執行環境、授權與 scope 判斷、寫入流程、指令探索與服務總覽
- [references/services.md](references/services.md)：各服務讀寫指令範例、所需 scope，以及「待觀察的 script 候選」
