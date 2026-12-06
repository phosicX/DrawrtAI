# Team

4 people, 4 agents, one commit history. **Author identity comes from each machine's `git config user.name`** —
never from the folder, never from IP, never from the Windows account.

| Member (git user.name) | GitHub | Owns | Machine notes |
|---|---|---|---|
| `phosicX` | phosicX | repo admin, ComfyUI host, ADR/审核 | 有 ComfyUI + 全部模型；它的地址由各机 `.env` 的 `COMFY_BASE_URL` 提供 |
| `q-u123` | q-u123 | 待分配 | 无本地 ComfyUI，走 `COMFY_BASE_URL` |
| `1OvO1666` | 1OvO1666 | 待分配 | 同上 |
| `zhaonaozi` | zhaonaozi | 待分配 | 同上 |

Rules:

- Every ticket is claimed in the tracker before work starts (`gh issue edit <n> --add-assignee @me`).
- Every PR is merged by someone **other than** its author (`git merge --no-ff` / `gh pr merge --no-ff`).
- `git shortlog -sn` is the source of truth for who did what — keep the identity on your own machine correct.

## Per-machine identity

Two lines in each machine's `.env` (gitignored). **Never hardcode the host address anywhere else** —
the host IP changes with the network, so `COMFY_BASE_URL` is the single source of truth:

```
MEMBER=<your git user.name>
COMFY_BASE_URL=http://127.0.0.1:8188        # on the ComfyUI host
COMFY_BASE_URL=http://phosicX:8188          # everywhere else (prefer the hostname)
```

If the hostname does not resolve, run `.\scripts\whoami.ps1` on the host and use the
`suggested for others` line it prints.

Verify at any time:

```powershell
.\scripts\whoami.ps1
```
