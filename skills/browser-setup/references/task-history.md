# Workbench 任务历史

当任务实际进入 Workbench 技能流程时，由助手自动执行以下步骤。通过插件内 `scripts/browserctl` 的绝对路径从用户项目目录运行命令。已知项目根目录时传 `--project`；`browserctl` 另外记录命令执行时的工作目录。历史库沿用当前任务的 `--home` 或 `BROWSER_WORKBENCH_HOME`，SSH 任务也在控制端查询和写入。

1. **开始新目标**时，从目标、组件或现象取简短关键词，执行 `browserctl history search QUERY --project PROJECT`，优先查看本项目的命中记录，也可参考其他项目的经验。按需用 `browserctl history show ID` 查看详情，检查现有环境和版本是否仍适用。然后执行 `browserctl history task start TITLE --project PROJECT`，保留返回的任务 ID。任务在多个 Workbench 技能间切换、分步执行或等待时共用该 ID。继续已有任务时沿用当前 ID。需要找回 ID 时，加 `--kind task` 搜索并核对项目和目标，续接明确匹配的进行中记录；用户恢复同一项受阻任务时也可沿用其原 ID。
2. **遇到具体难点**时，用组件名、错误类型或脱敏后的症状重新搜索。需要聚焦排查经验时加 `--kind note`。历史记录提供排查线索，按本轮证据验证后再采用。有经验证的通用解决办法时，执行 `browserctl history note TITLE --symptom SYMPTOM --solution SOLUTION --task ID --project PROJECT` 保存一条简短经验。
3. **结束任务**时，在交付前执行 `browserctl history task finish ID --status completed --summary SUMMARY`。遇到无法继续的阻碍时使用 `--status blocked`，记录实际已验证的结果和剩余阻碍。按需用 `--session SESSION` 关联环境，用 `--artifact PATH` 关联用户已要求保存的产物；只留路径。等待用户操作或继续中的阶段沿用当前记录，等任务结束再回填。

标题、关键词、经验和总结只写必要的脱敏信息。凭据、访问链接、抓包、页面或请求正文、对话和命令原始输出留在各自业务流程。`session start` 和 `session recreate` 由控制命令记录环境事件。历史查询或写入失败时继续原任务，用户无需手动维护历史。数据位置及旧记录导入见[存储说明](../../../docs/storage.md#任务历史)。
