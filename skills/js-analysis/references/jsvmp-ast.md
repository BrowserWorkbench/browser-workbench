# JSVMP 行为追踪与 AST 恢复

已提供可执行的保守 AST 流水线，命令、跳过条件和验证边界见 [配套工具](automation-tools.md)。先用它处理确定的字面量/分支，再按本文恢复需要的 dispatcher 或 VM 切片；不要把流水线完成当成去虚拟化成功。

已提供 [定点追踪与批量回归工具](targeted-tracing-and-batches.md)：对已定位的函数/VM 状态使用 CDP 日志点、生成前后配对记录与 handler 观察表，并批量比较浏览器基线与 iv8。下面的轨迹模板仍用于显式离线插桩。

## 选择恢复深度

- A：只解释目标输出。定位 sink 依赖的 opcode 窗口、常量和状态读写，恢复一个经过验证的切片。
- B：需要覆盖多条相关路径。识别 dispatcher、PC/栈/寄存器、常量池、作用域、调用约定与异常处理，建立 handler 语义表和分支关系。
- C：多输入场景确实需要统一执行。恢复最小解释器或 IR，列出支持的 opcode/输入域，遇到未知指令明确失败。不要默认重写整个 VM。

先证明字节码/常量池来自哪里、何时解码、是否自修改；不要把外层 switch 混淆自动认作字节码 VM。保持原始代码与每一步转换产物的哈希，日志对应具体版本和执行轮次。

## 在状态边界采样

围绕已定位的 dispatcher/handler，在取指前、状态写回后或输出点记录：序号、PC before/after、opcode、必要 operands、读写位置与值、栈指针/相关栈片段、分支选择和 sink。记录基本块/调用深度有助于识别重复轮次。捕获选定值的当时快照，不保留会继续变化的数组引用。

先窄化目标输入、PC 范围、调用层和事件上限。全局 Proxy/getter/toString 包装会改变程序可观察行为；优先断点和局部显式插桩，保留未经插桩的结果作对照。暂停与日志也会影响时序，时间敏感路径单独验证。

自带模板 `assets/trace_helpers.js` 不自动安装任何 hook。将它加载到离线脚本，或在所需页面上下文显式执行，然后在已经识别的状态迁移处使用：

```javascript
const trace = createWorkbenchTrace(2000);
// pc/opcode/sp/result 是分析时已识别的标量；此处不是通用 VM 变量名。
trace.record('step', JSON.stringify({pcBefore: pc, opcode, spBefore: sp}));
// 原指令执行后，再记录需要比较的变化；勿再次执行 getter/运算来取值。
trace.record('sink', JSON.stringify({result}));
const evidence = trace.snapshot();
```

JSON 序列化由调用方显式完成，仅选择已读取的标量/副本，避免遍历 Proxy、getter 或循环对象；BigInt、undefined、NaN、Infinity、-0 及二进制请先做明确的带类型编码。模板限制条数和每条字符数，返回 dropped/invalid/oversized。`complete` 只表示提交给记录器的事件没有丢失，不表示覆盖了整个 VM；声明采样窗口和未覆盖分支。它创建一个同名全局函数，使用前确认没有冲突，现场使用后清理自己注入的记录器/探针。

## 从行为恢复语义

为每个已观察 handler 保存输入状态、读取、写入、跳转、异常和返回语义。区分栈值与引用、数组别名、位运算截断、闭包槽和真实 JS 调用；调用时的 `this`、参数顺序与异常路径不能省略。多条 opcode 可能共享 handler，一个 handler 也可能有条件语义。

先恢复与目标 sink 有因果联系的路径，再以不同输入触发相关分支，比较检查点。单条轨迹证明的是该路径，不足以推断未执行 opcode 或全域等价；未知项写入表中，不能填成 no-op 后宣称通过。

## AST 每一步都保留语义

解析时匹配真实 sourceType/语法特性。先做格式化、作用域绑定和显式常量等低风险变换；字面量内联需绑定稳定且读取位置合法，不能改赋值左侧、update、delete 或迭代写入。字符串表解码只执行已经证明纯净的最小解码函数，不运行整份未知脚本来“预计算”。

控制流展开须证明 dispatcher 初值、转移、退出及异常路径；保留短路、求值顺序、TDZ、闭包、`this`、direct eval 和 try/finally。if 链变 switch 时，相同的判别表达式文本不足以保证等价：必须证明重复求值无副作用且中途值稳定。

每个 pass 单独保存、重新解析并用同输入比较结果与关键状态，出现首次差异回退该 pass。可读性提升、handler 数量减少都不能代替行为等价证据。
