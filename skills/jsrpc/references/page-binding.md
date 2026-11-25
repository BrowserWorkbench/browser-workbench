# 页面绑定

先 `rpc targets SESSION`，按用户需要的 URL 选择准确 `target_id`。attach 使用 target 的当前主 frame；`--frame` 仅选择该 target 内实际存在默认 execution context 的 frame。跨进程 iframe 如果不在此 target 中会报错，不回退到主页面。

每个绑定记录 target、frame、不可复用的 execution-context unique ID、URL 和独立 client ID。同一活上下文重复 attach 返回原 client；上下文销毁、页面导航、RPC 断线后将其标为 stale。刷新、跳转、停止再恢复或重建环境后，应重新 attach 并 register。不会自动注入新页面。

服务的 CDP 连接独立于用户现有调试客户端，仅启用 Runtime/Page 域以读取上下文和执行明确注册的函数。不启用 Debugger、不移除断点、不关闭页面、不修改代理。

detach 只删除本插件自己的 Symbol 命名空间并关闭两端连接。桥接不自动重连，因此不会发生踢掉客户端后又重新注册的情况。此前已执行的代码或仍在执行的异步任务可能留有副作用，不能宣称 detach 撤销了它们。
