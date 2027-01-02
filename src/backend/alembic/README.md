# 数据库迁移

- 商业版迁移在 `versions/`，社区版在 `ce/overlay/src/backend/alembic/versions/`。SQLite（桌面版、一键安装）不跑迁移：表结构由模型对账，数据改动由 `core/foundation/db/upgrades/data_repair.py` 的 `_ONCE_STEPS` 补做。同一份数据改动要登记三处，漏掉 SQLite 会被 `tests/misc/test_data_repair_steps.py` 拦下。
- **回滚靠备份，不靠 `downgrade`。** 有几个版本删除了数据，`downgrade` 会直接报错。升级前先备份数据库。
- 每个迁移单独提交，等锁最多 10 秒（`env.py`）。中途失败会停在最后一个成功的版本，入口脚本会从那里重试。
- 迁移不要导入业务模型或服务：它们以后会变，旧库会因此升不上去。只写明需要的列（`sa.table(...)`）。
- 大表：索引用 `core/foundation/db/upgrades/concurrent_indexes.py` 建；数据按主键分批改；多个列用一条 `ALTER TABLE` 加。
- 模型和迁移要一致。`tests/migrations/test_enterprise_chain.py` 和社区版的 `ce_release/test_schema_upgrade.py` 会比较两边，需要设置 `TEST_POSTGRES_URL`。
