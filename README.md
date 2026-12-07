# 种子交换站 · 豆种混装核对

豆种混装后，志愿者用这个网页核对各袋错种数的可能范围，决定先复查哪一袋、放行哪一袋。

## 功能

- **核对单**：可建多份核对单，每份记录一次混装事件；全部记录存入 SQLite。
- **袋子初始数据**：最多 12 只袋，登记每袋初始总粒数与错种数（登记倒袋或补记后锁定）。
- **倒袋登记**：按先后最多登记 20 次，每次填来源袋、目标袋、粒数；自动校验粒数不超过来源袋当前存量。
- **范围核算**：把每次倒袋转移的错种数建模为未知整数，用 MILP（scipy/HiGHS）枚举所有可能分法，
  算出各袋当前错种数的**下限与上限**。
- **复查优先级**：下限最高者优先；下限相同比上限。
- **补记**：可补记任一步之后某袋清点出的准确错种数，所有**有效**补记一起重算；
  与已有记录相抵触的补记会被退回，原结果保持不变。
- **冲突标注与暂停放行**：若旧单里已存在两条互相矛盾（或与初始数/倒袋不相容）的清点，
  核对页与 `results.json` 仍可正常打开（不再 500），但会显著标明冲突原因、定位疑似互斥的补记，
  并把 `release_suspended` 置为 `true`、不输出范围与放行结论。
- **对照纸本撤回填错补记**：志愿者核对纸质清点单后，在补记表勾选填错的记录并整批撤回。
  撤回是**软删除**：被选补记保留原错种数与步号，标记为“已撤回”（含撤回时间）留档；
  此后核算、放行、新补记校验只使用 `status='active'` 的记录。
- **撤回的事务性校验**：只有当
  1. 所选补记都属于本单且仍存在（未被“清空重填”等清除），
  2. 所选记录都还是“有效”状态（不能重复撤回已撤回条目），
  3. 撤回后余下的有效补记与袋子初始数、全部倒袋记录仍然相容，
  全部满足时才写库；任一不满足都会在页面说明原因，**整次撤回不生效、不改动任何记录**。
- **放行**：仅在记录自洽时，错种上限为 0 的袋才标记为“可放行”；冲突未解除时全部暂停放行。
- **旧库自动迁移**：启动时为旧版 `measurements` 表补充 `status` / `withdrawn_at` 列与索引，
  旧行默认 `active`；迁移幂等且容忍多进程同时启动。

## 启动（Docker Compose）

```bash
docker compose up --build
```

打开 http://localhost:5000 。数据保存在名为 `seedcheck-data` 的卷里（SQLite，路径 `/app/data/app.db`）。

### 从核对页演示“旧单恢复 + 撤回失败”

1. 另开终端播种一份两笔矛盾清点的旧单（也可直接使用卷里已有的问题旧单）：

   ```bash
   docker compose exec web python scripts/seed_conflict_case.py
   ```

   脚本会打印核对页与 JSON 地址（默认 http://localhost:5000/case/1 一类）。
2. 打开核对页：顶部红色冲突横幅说明哪两条补记互斥（表格中以红底 + “冲突疑似”标出 `#1`、`#2`），
   第四节显示“暂停放行”；袋子初始数、倒袋记录、三条清点记录全部可查。
3. 打开 `http://localhost:5000/case/<id>/results.json`：HTTP 200，
   含 `"conflict": true`、`"release_suspended": true`、`"conflicting_measurement_ids": [1, 2]`
   与中文 `reason`，`results` 为空数组。
4. **撤回失败实测**：在第三节只勾选无关的 `#3`（或在批次里混入已不存在的编号），点“撤回勾选的补记”。
   页面提示“整次撤回未生效”及原因（余下记录仍矛盾 / 记录已不存在），刷新数据库可见没有任何行被改动。
5. **撤回恢复实测**：对照纸本确认 `#2`（第 1 次倒袋后第 2 袋错种=3）填错（真值应为 10），
   只勾选 `#2` 并撤回。成功提示后：
   - `#2` 仍显示原值 3 与步号 1，状态变为“已撤回”并带撤回时间，不再有勾选框；
   - 页面冲突横幅消失、结果表恢复：第 1 袋 `(0,0)` 可放行，第 2 袋 `(10,10)` 待复查；
   - JSON 变为 `"conflict": false`、`"release_suspended": false`；
   - 再次勾选/提交 `#2` 会被拒绝（“此前已标记为已撤回……整次撤回未生效”）。
6. 恢复后可在第三节补记正确值（如第 1 次倒袋后第 2 袋错种=10），系统按有效记录重算。

## 本地开发

```bash
pip install -r requirements.txt
python app.py            # 或 flask --app app run
```

也可用与容器相同的 WSGI 入口运行：

```bash
gunicorn --bind 0.0.0.0:5000 app:app
```

播种演示旧单（本地默认写入 `./data/app.db`）：

```bash
python scripts/seed_conflict_case.py
```

## 测试

```bash
pip install pytest
pytest tests/ -v
```

- `tests/test_solver.py`：求解器单元测试（手算可验证场景）+ 冲突诊断定位测试。
- `tests/test_app.py`：端到端测试（先分后合、补记后放行、冲突退回、输入校验、
  旧单页面/JSON 不 500、撤回恢复、撤回失败整批回滚、重复撤回/已清空拒绝、旧库迁移）。

## 接口

- `GET /case/<id>`：核对页（冲突时仍返回 200，展示冲突原因、全部记录与撤回勾选表单）。
- `GET /case/<id>/results.json`：各袋当前总粒数、错种下限/上限、是否可放行、复查优先级（JSON）。
  冲突时返回 `conflict=true`、`release_suspended=true`、`reason`、`conflicting_measurement_ids`，
  且 `results=[]`；自洽时额外带 `conflict=false`。
- `POST /case/<id>/measurements/withdraw`（别名 `/case/<id>/withdraw-measurements`、
  `/case/<id>/withdraw`）：表单字段 `withdraw_ids`（可重复，多值；兼容 `ids`），
  整批软撤回；失败时 302 回核对页并带错误闪讯，不写库。
- 其余写接口：`POST /cases`、`POST /case/<id>/bags`、`POST /case/<id>/ops`、
  `POST /case/<id>/measure`、`POST /case/<id>/reset`。
