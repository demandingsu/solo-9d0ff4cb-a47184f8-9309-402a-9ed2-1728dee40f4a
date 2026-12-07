#!/usr/bin/env python3
"""播种一份“两笔互相矛盾清点”的旧单，用于演示冲突标注与撤回修复。

正常网页录入会在第二条矛盾补记时退回；本脚本直接写库（绕过录入校验），
模拟升级前的旧版本或人工导入留下的历史数据——正是本修复要救回的“旧单”。

用法（本地）：
    python scripts/seed_conflict_case.py

用法（Docker Compose，服务已启动后在容器内执行）：
    docker compose exec web python scripts/seed_conflict_case.py

脚本使用应用同一个 DATABASE_PATH（Compose 中为 /app/data/app.db，位于
seedcheck-data 卷）。执行后会打印核对页地址与建议的撤回编号。
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as dbmod  # noqa: E402


def main():
    dbmod.init_db()  # 确保表与迁移后的 status 列存在
    path = dbmod.db_path()
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute("INSERT INTO cases(name) VALUES (?)", ("演示旧单·两笔矛盾清点",))
        cid = cur.lastrowid
        conn.executemany(
            "INSERT INTO bags(case_id, bag_no, init_total, init_wrong) VALUES (?,?,?,?)",
            [(cid, 1, 100, 10), (cid, 2, 0, 0)],
        )
        conn.execute(
            "INSERT INTO ops(case_id, seq, src, dst, amount) VALUES (?,?,?,?,?)",
            (cid, 1, 1, 2, 30),
        )
        # #a：第1次倒袋后第1袋错种=0 => 10 个错种全部倒到了第2袋；
        # #b：第1次倒袋后第2袋错种=3  => 与 #a 互斥（纸本核对应为 10，#b 填错）。
        ma = conn.execute(
            "INSERT INTO measurements(case_id, after_step, bag_no, wrong, status) "
            "VALUES (?,?,?,?, 'active')",
            (cid, 1, 1, 0),
        ).lastrowid
        mb = conn.execute(
            "INSERT INTO measurements(case_id, after_step, bag_no, wrong, status) "
            "VALUES (?,?,?,?, 'active')",
            (cid, 1, 2, 3),
        ).lastrowid
        conn.commit()
    finally:
        conn.close()

    port = os.environ.get("PORT", "5000")
    print(f"已播种矛盾旧单：case id={cid}，矛盾补记 #{ma} 与 #{mb}")
    print(f"  核对页：     http://localhost:{port}/case/{cid}")
    print(f"  结果 JSON：  http://localhost:{port}/case/{cid}/results.json")
    print(f"  演示修复：在核对页第三节勾选 #{mb}（第1次倒袋后第2袋错种=3，填错）")
    print("            点“撤回勾选的补记”；亦可先只勾另一条无关记录观察整批失败。")


if __name__ == "__main__":
    main()
