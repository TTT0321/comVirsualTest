# AGENTS.md

## 检查命令

```powershell
python -m uv run ruff check .          # 静态检查
python -m uv run ruff format --check . # 格式检查
python -m uv run pytest -q             # 测试
```

`uv` 是 Python 模块，必须写 `python -m uv`，裸 `uv` 不在 PATH 上。CI 跑同样三条（`.github/workflows/check.yml`）。

## 环境陷阱

**git 静默漏文件。** `core.fsmonitor`、`core.untrackedCache`、`core.ignorestat` 任一为 `true` 时，`git add` 与 `git status` 会漏掉改动过的文件——症状是「代码明明改了，git 看不见」，极易误判成编辑失败。三个都设为 `false`：

```powershell
git config --global core.fsmonitor false
git config --global core.untrackedCache false
git config --global core.ignorestat false
```

## Agent skills

### Issue tracker

Issues and specs live as GitHub issues, managed with the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage roles, label strings identical to the role names. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Coding standards

Judgement calls the linter can't check. See `CODING_STANDARDS.md`.
