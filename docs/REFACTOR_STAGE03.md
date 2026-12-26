# 阶段3重构说明（R4 继续 / R5 继续 / R8-B / R10 小步）

基线：`refactor/stage01` `7bc44aa`（`v0.9.0-preview.27`）；分支：`refactor/stage3`；版本：`v0.9.0-preview.28`。
不触碰 `main` / `preview`。

## 提交

- R4：`be51945 refactor(entry): R4 继续拆分回合收尾与指标记录`
- R5：`089c7e2 refactor(storage): R5 启动建库/迁移/长期记忆初始化移出事件循环`
- R8-B：`14cd57c refactor(runtime): R8-B 引入 ActivePluginSlot 并同步兼容镜像`
- 工具去重：`1182fc0 refactor(util): 统一 character/proactive 的 HH:MM 解析`
- R10：`26d5dd7 refactor(login): R10 抽取纯SVG图表模块并保持页面加载顺序`

## 验证

- 纯标准库全量：`Ran 441 tests ... OK (skipped=37)`
- AstrBot 4.26.5 本地全量：`Ran 441 tests ... OK`
- frontend：`node --check pages/login/charts.js`、`node --check pages/login/app.js` 通过

## 未做/后续

- R10 仍非完整前端重构：登录表单/后台页面脚本仍较大，只拆出图表模块；无浏览器 headless 回归。
- 其余同步 SQLite 访问（主链路/页面/归档）仍未全面线程化。
- `preview` / `main` 未合并。
