# age 安装记录（每台机器各装一次）

memsync 用 [age](https://age-encryption.org) 做**文件级**加密：每个会话文件独立加密成 `.age`，可以同时写给多台机器的公钥。

## 本机（w00812612-8frfw）安装事实

| 项 | 值 |
| --- | --- |
| age 版本 | v1.4.0（2026-12-01 发布） |
| 下载地址 | `https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-windows-amd64.zip` |
| 安装包 sha256 | `127128b0b996b289f83515cf623665c720260cbfbb3546fbf5954e5f50b7b45f` |
| 安装包大小 | 20,272,849 B |
| 二进制位置 | `%USERPROFILE%\.memsync\bin\age.exe`、`age-keygen.exe` |
| 私钥位置 | `%USERPROFILE%\.memsync\age\key.txt`（ACL：仅 当前用户 / SYSTEM / Administrators） |
| 公钥 | 见 [data/machines.json](../data/machines.json) 的 `age_recipient` |
| 证书校验 | 走公司代理（TLS 被中间人拦截），Python 用「公共 CA + 华为内网根证书」合并包校验通过 |

**二进制不进 Git**：20 MB 的 exe 不该进版本库，也不该跟着会话数据一起同步；每台机器本地安装，版本和 sha256 记在这里做一致性核对。

## 密钥类型的选择

- v1.4.0 默认生成**抗量子混合密钥**（ML-KEM-768 + X25519），公钥约 1959 字符。
- 本项目用 `age-keygen -pq=false` 生成**经典 X25519**（公钥 62 字符）：任何 age 版本、任何语言的 age 实现都能解，便于以后做手机端/第三方工具；代价是 age 1.4 会提示 `the encrypted file could be decrypted by a future quantum computer`。
- 需要抗量子时：再生成一对 PQ 密钥，把它加进 `machines.json` 并一次性重加密（用 X25519 私钥解密 → 用两个收件人重新加密）。旧文件可选择保留。

## 在另一台机器上安装

```powershell
# 1. 下载并校验（与本文档记录的 sha256 比对）
$zip = "$env:TEMP\age.zip"
Invoke-WebRequest -Uri 'https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-windows-amd64.zip' -OutFile $zip
(Get-FileHash $zip -Algorithm SHA256).Hash

# 2. 解压、安装
Expand-Archive $zip "$env:TEMP\age-x" -Force
New-Item -ItemType Directory -Force "$env:USERPROFILE\.memsync\bin" | Out-Null
Copy-Item "$env:TEMP\age-x\age\age.exe","$env:TEMP\age-x\age\age-keygen.exe" "$env:USERPROFILE\.memsync\bin\"

# 3. 生成密钥（X25519），把公钥登记进 data/machines.json
& "$env:USERPROFILE\.memsync\bin\age-keygen.exe" -pq=false -o "$env:USERPROFILE\.memsync\age\key.txt"
& "$env:USERPROFILE\.memsync\bin\age-keygen.exe" -y "$env:USERPROFILE\.memsync\age\key.txt"

# 4. 收紧私钥权限
icacls "$env:USERPROFILE\.memsync\age\key.txt" /inheritance:r /grant:r "${env:USERNAME}:(F)" /grant:r "SYSTEM:(F)" /grant:r "Administrators:(F)"
```

## 备份与恢复

- **私钥丢了，历史密文就永久解不开。** 至少把 `key.txt` 抄一份到离线介质（U 盘/密码管理器附件），不要放进这个仓库，也不要放进任何会被同步的目录。
- 私钥泄露 = 该机器能解压解全部历史；处置办法是给其他机器重新加密（换收件人）并轮换该机器的密钥。

## 已知小坑

- `age-keygen` 在 Windows 上总会警告 `writing secret key to a world-readable file`：它按 POSIX 权限位判断，Windows 上拿不到等价信息，是**误报**；以 `icacls` 的结果为准。
- `age` 的命令行把 `"# created: ..."` 写进密钥文件头，只把 `Public key: ...` 打到 stderr；脚本里不要指望 stderr 有 created。