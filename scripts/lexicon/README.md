# scripts/lexicon —— 词库种子抽取与清洗（#104）

把本机参考文件 `tmp/提示词生成器.html` 里的精选标签库清洗成 SFW 种子
`data/lexicon/tags.json`，并输出一份只含计数的 `data/lexicon/report.json`。
参考 HTML 与违禁词表都在本机、不进仓库，因此**清洗是一次本地步骤**；CI 只守产物结构
与合成词测试（`tests/test_lexicon_seed.py`）。

## 运行

```powershell
# 需要本机存在：
#   tmp/提示词生成器.html                参考 HTML（gitignored）
#   var/moderation/blocklist.txt         与 L1 审核共用的违禁词表（gitignored，格式见 docs/moderation.md）
.\.venv\Scripts\python.exe scripts\lexicon\build.py
```

可选用参数：`--html`、`--blocklist`、`--out`、`--report`、`--source`。
违禁词表缺失或解析不出词条时脚本直接失败，不会只用内置最小集悄悄跑完。
重跑是确定性的：同一份参考 HTML + 同一份词表得到逐字节相同的产物。

## 处理规则（ADR-0009 §2 决定 5–8、11）

1. **抽取**：只做文本解析，不执行 JS；读取 `window.PG_TAGS` 的 19 个分类
   （每行 `en|zh`）、`window.PG_EXTRA_ZH` 与 `window.PG_ZH_SYNONYM`（每行 `中文|english`）。
2. **白名单**：19 类全部保留，分类 id 固定为
   `style`、`artist`、`composition`、`camera`、`lighting`、`base`、`body`、`pose`、
   `expression`、`hair`、`face`、`clothing`、`accessory`、`environment`、`weather`、
   `props`、`negative`、`extra`、`text`。出现白名单外的分类或缺少任一类都会失败。
3. **违禁词扫描**：逐条检查 `en` 与 `zh`，使用 `app/services/text_gate.py` 的
   `BUILTIN_RULES`（审核的内置最小集，代码里已有）叠加本机 `var/moderation/blocklist.txt`
   （与审核共用，仓库不新增词表）。报告只写每类 `extracted / malformed / blocked / duplicate / kept`
   计数，不写任何词。
4. **人工抽查**：合并前按类别人工复核一遍种子的 `en`、`zh` 与 `aliases_zh`，重点看
   `style`、`body`、`clothing`、`negative`、`extra`、`text` 这些参考文件里混有成人内容的类别；
   结论只写类别与计数（记在 PR / 票里），不写具体词。发现残留时先补本机词表再重跑，不手改种子。
5. **去重**：`en` 大小写不敏感唯一；`negative` 优先，其余按上面 19 类的原顺序先到先得。
6. **id**：`en` 小写、非字母数字折叠为 `_`；冲突时按输出顺序追加 `_2`、`_3`…
   输出顺序固定为 19 类原顺序、类内原顺序。
7. **中文别名**：`PG_EXTRA_ZH` 与 `PG_ZH_SYNONYM` 按 `en` 匹配并入存活词条的
   `aliases_zh`；匹配不上、命中违禁词、与 `zh` 相同或与已有别名重复的丢弃并计数
   （`aliases.unmatched / blocked / duplicate`）。别名只用于检索，不作为可选词条。
   去重只影响 `aliases_zh`，不改 `zh` 主字段。

## 产物

`data/lexicon/tags.json`：

```json
{
  "schema_version": "drawrtai.lexicon/1",
  "source": { "kind": "reference-html", "file": "tmp/提示词生成器.html", "categories": 19 },
  "tags": [
    { "id": "…", "category": "…", "en": "…", "zh": "…", "aliases_zh": ["…"] }
  ]
}
```

`data/lexicon/report.json` 只含 `schema_version`、`categories`（每类计数）、`totals` 与
`aliases`（别名匹配/丢弃计数）；不含任何词条原文或词表内容。

## 边界

- 不提交原始参考 HTML；不提交 `var/moderation/blocklist.txt`；报告与文档不写具体词。
- CI 不跑抽取：测试用合成 HTML、合成词表与临时目录，不依赖外网 / GPU / MySQL。
- 新增/修改真实词条走管理员接口（#105），不要手改 `data/lexicon/tags.json`。
- `artist` 类按 19 类白名单保留真实艺术家名；AGENTS §6 的「拦截真人姓名类提示词」目前是
  `docs/moderation.md` 记录的已知缺口，需在 #108 导入文生图前决定归属。本脚本不自行改分类口径。

## 重建向量索引（#106）

`var/lancedb/` 是派生缓存（gitignored）。主应用启动时会校验索引元数据，
管理员写入后由主应用后台增量同步；也可以手动全量重建：

```powershell
.\.venv\Scripts\python.exe scripts\lexicon\build_index.py
```

需要 `.env` 里的 `DRAWRTAI_EMBEDDING_KEY`（未设回退 `DRAWRTAI_PROMPT_KEY`）。
删掉 `var/lancedb/` 后重跑即可；脚本与主应用日志只记条数 / 版本 / 维度 / 耗时，
不记 query 原文与词条全文。
