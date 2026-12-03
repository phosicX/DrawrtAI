# Issue tracker: GitHub

Issues and specs for this repo live as GitHub issues on **`phosicX/DrawrtAI`** (private repo).
Use the `gh` CLI for all operations.

> **`gh` is not on PATH in this environment.** Use the full path:
> `C:\Program Files\GitHub CLI\gh.exe` (or add it to PATH and restart the agent host).
> Every `gh` command below assumes `$gh = 'C:\Program Files\GitHub CLI\gh.exe'`.

## Conventions

- **Create an issue**: `& $gh issue create --title "..." --body "..."`. Use a heredoc for multi-line bodies.
- **Read an issue**: `& $gh issue view <number> --json number,title,body,labels,comments`.
- **List issues**: `& $gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'` with appropriate `--label` and `--state` filters.
- **Make an issue a sub-issue of a parent**: `& $gh issue create --parent <parent> ...`, or `& $gh issue edit <parent> --add-sub-issue <child>` afterwards.
- **Blocking**: use GitHub's native issue dependencies — `& $gh issue edit <child> --add-blocked-by <blocker>`.
  Where that is unavailable, fall back to a `Blocked by: #<n>, #<n>` line at the top of the child body.
  A ticket is unblocked when every blocker is closed.
- **Comment on an issue**: `& $gh issue comment <number> --body "..."`
- **Apply / remove labels**: `& $gh issue edit <number> --add-label "..."` / `--remove-label "..."`
- **Close**: post the explanation with `& $gh issue comment <number> --body "..."`, then `& $gh issue close <number>`.

Infer the repo from `git remote -v`; `gh` does this automatically when run inside a clone.
Before the first `gh issue create` of a session, confirm the target with
`& $gh repo view --json nameWithOwner` — it must be `phosicX/DrawrtAI`.

## Pull requests as a triage surface

**PRs as a request surface: no.**

When set to `yes`, PRs run through the same labels and states as issues, using the `gh pr` equivalents:

- **Read a PR**: `& $gh pr view <number> --comments`, `& $gh pr diff <number>`
- **List external PRs for triage**: `& $gh api --paginate 'repos/{owner}/{repo}/pulls?state=open' --jq '.[] | select(.author_association | IN("OWNER","MEMBER","COLLABORATOR") | not) | {number, title, author: .user.login, author_association, labels: [.labels[].name]}'`

## Team workflow for this repo

This is a 4-person coursework repo with one ticket per branch:

- Tickets are created by `/to-tickets` and labelled `ready-for-agent`.
- An implementing agent **claims** a ticket with `& $gh issue edit <n> --add-assignee @me` before starting.
- Implementation lands as a PR against `main`; merged with `--no-ff` by **a different person**.
- Status is reported back into the ticket as a comment, then the ticket is closed.

## When a skill says "publish to the issue tracker"

Create a GitHub issue.

## When a skill says "fetch the relevant ticket"

Read it as in **Read an issue** above.
