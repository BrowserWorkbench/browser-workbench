# Contributing

## Development setup

From a source checkout, use Python 3.12+, uv and Node.js 22+ to prepare the test environment.

```bash
uv venv --python 3.13
uv pip install --python .venv/bin/python '.[capture,http,http-go]'
uv pip check --python .venv/bin/python
npm ci --ignore-scripts --prefix skills/js-analysis/scripts/ast
```

Format tracked code with `.venv/bin/python scripts/format_code.py --write`. Use `--check` to verify it. Run the tests for the behavior you changed. [Test commands and local/SSH acceptance](docs/testing.md)

## Third-party components and security fixes

1. 第三方组件统一使用上游官方发行包，保留既有版本与哈希校验。不自行编译或修改上游源码、二进制。目标平台缺包时，说明缺口。项目适配代码独立维护。
2. 安全修复优先升级上游正式版本并遵守其依赖约束。确需额外改动时，先向维护者 KingFalse 说明问题证据、受影响组件、可选方案及兼容性和回退影响。自行编译或修改上游组件须经维护者明确授权，已有授权仅适用于原范围，同一改动无需重复确认。
3. 分发第三方组件时保留上游署名和许可文本。[第三方软件声明](THIRD_PARTY_NOTICES.md)

Pin direct Python dependencies in `pyproject.toml`. When Docker runs the dependency layer, uv resolves transitive dependencies within upstream constraints. Installation and audit use that build's list of versions and hashes. To refresh dependencies, rebuild without that cached layer and rerun acceptance. [Audit reports](docs/testing.md#依赖审计)

## Pull requests

Describe the change, the checks you ran and any platforms you could not verify. For session changes, preserve the saved Docker target, container identity and label checks, the loopback gateway, and persistent data on stop or recreate. Use synthetic examples and keep raw reports in `artifacts/` or `validation/`. [Release guide](docs/releasing.md)
