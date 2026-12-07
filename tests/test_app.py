"""端到端测试：先分后合、补记后放行、冲突退回、输入校验。"""
import os
import sys
import tempfile

os.environ["DATABASE_PATH"] = os.path.join(tempfile.mkdtemp(prefix="seedcheck-"), "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from app import create_app


@pytest.fixture()
def client():
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        yield c


def new_case(client, name="测试单"):
    r = client.post("/cases", data={"name": name})
    assert r.status_code == 302
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def set_bags(client, cid, bags):
    data = {}
    for i, (t, w) in enumerate(bags, start=1):
        data[f"total_{i}"] = t
        data[f"wrong_{i}"] = w
    return client.post(f"/case/{cid}/bags", data=data, follow_redirects=True)


def add_op(client, cid, src, dst, amount):
    return client.post(
        f"/case/{cid}/ops",
        data={"src": src, "dst": dst, "amount": amount},
        follow_redirects=True,
    )


def measure(client, cid, step, bag, wrong):
    return client.post(
        f"/case/{cid}/measure",
        data={"after_step": step, "bag": bag, "wrong": wrong},
        follow_redirects=True,
    )


def results(client, cid):
    r = client.get(f"/case/{cid}/results.json")
    assert r.status_code == 200
    return r.get_json()["results"]


def test_index_and_create_case(client):
    assert client.get("/").status_code == 200
    cid = new_case(client, "3号货架")
    r = client.get(f"/case/{cid}")
    assert r.status_code == 200
    assert "3号货架" in r.get_data(as_text=True)


def test_split_then_merge(client):
    """先分后合：1号分入2、3号，再全部合入4号，错种应全部确定在4号。"""
    cid = new_case(client, "先分后合")
    set_bags(client, cid, [(100, 10), (0, 0), (0, 0), (0, 0)])
    for src, dst, n in [(1, 2, 50), (1, 3, 50), (2, 4, 50), (3, 4, 50)]:
        r = add_op(client, cid, src, dst, n)
        assert "已登记" in r.get_data(as_text=True)
    rows = results(client, cid)
    by_bag = {r["bag"]: r for r in rows}
    assert (by_bag[4]["min_wrong"], by_bag[4]["max_wrong"]) == (10, 10)
    for b in (1, 2, 3):
        assert (by_bag[b]["min_wrong"], by_bag[b]["max_wrong"]) == (0, 0)
        assert by_bag[b]["releasable"]
    assert not by_bag[4]["releasable"]
    assert rows[0]["bag"] == 4 and rows[0]["priority"] == 1  # 4号嫌疑最大排第一
    html = client.get(f"/case/{cid}").get_data(as_text=True)
    assert "可放行" in html and "待复查" in html


def test_measure_then_release(client):
    """补记后放行：部分倒袋后两袋都有嫌疑，补记 1 号无误后 1 号放行。"""
    cid = new_case(client, "补记后放行")
    set_bags(client, cid, [(100, 10), (0, 0)])
    add_op(client, cid, 1, 2, 30)
    by_bag = {r["bag"]: r for r in results(client, cid)}
    assert not by_bag[1]["releasable"] and not by_bag[2]["releasable"]
    r = measure(client, cid, 1, 1, 0)
    assert "已补记" in r.get_data(as_text=True)
    by_bag = {r["bag"]: r for r in results(client, cid)}
    assert (by_bag[1]["min_wrong"], by_bag[1]["max_wrong"]) == (0, 0)
    assert by_bag[1]["releasable"]  # 上限为 0 → 放行
    assert (by_bag[2]["min_wrong"], by_bag[2]["max_wrong"]) == (10, 10)
    assert not by_bag[2]["releasable"]


def test_conflicting_measure_rejected(client):
    """冲突退回：与初始数据或已接受补记矛盾的补记被退回，原结果不变。"""
    cid = new_case(client, "冲突退回")
    set_bags(client, cid, [(100, 10), (0, 0)])
    add_op(client, cid, 1, 2, 30)
    measure(client, cid, 1, 1, 0)  # 已接受：第1步后1号错种=0
    before = results(client, cid)
    # 与已接受补记冲突（2号必然是10）
    r = measure(client, cid, 1, 2, 3)
    assert "相抵触" in r.get_data(as_text=True)
    # 与初始数据冲突（初始1号就是10）
    r = measure(client, cid, 0, 1, 5)
    assert "相抵触" in r.get_data(as_text=True)
    # 超出该袋当时总粒数
    r = measure(client, cid, 1, 2, 31)
    assert "不可能是 31" in r.get_data(as_text=True)
    assert results(client, cid) == before  # 原结果保持不变
    # 一致的补记仍可接受
    r = measure(client, cid, 1, 2, 10)
    assert "已补记" in r.get_data(as_text=True)


def test_op_validation(client):
    cid = new_case(client, "倒袋校验")
    set_bags(client, cid, [(10, 2), (0, 0)])
    r = add_op(client, cid, 1, 2, 11)
    assert "倒不出" in r.get_data(as_text=True)  # 超过现有粒数
    r = add_op(client, cid, 1, 1, 5)
    assert "不能相同" in r.get_data(as_text=True)  # 自倒自
    r = add_op(client, cid, 1, 2, 0)
    assert "不能小于 1" in r.get_data(as_text=True)  # 倒 0 粒
    assert results(client, cid)  # 非法倒袋均未生效
    r = add_op(client, cid, 1, 2, 10)
    assert "已登记" in r.get_data(as_text=True)
    r = add_op(client, cid, 1, 2, 1)
    assert "倒不出" in r.get_data(as_text=True)  # 已倒空


def test_bag_validation_and_lock(client):
    cid = new_case(client, "袋子校验")
    r = set_bags(client, cid, [(10, 11)])  # 错种超过总数
    assert "不能超过总粒数" in r.get_data(as_text=True)
    # 袋号不连续（只填第1、3袋）
    r = client.post(
        f"/case/{cid}/bags",
        data={"total_1": 10, "wrong_1": 1, "total_3": 5, "wrong_3": 0},
        follow_redirects=True,
    )
    assert "连续填写" in r.get_data(as_text=True)
    set_bags(client, cid, [(10, 2), (5, 0)])
    add_op(client, cid, 1, 2, 3)
    r = set_bags(client, cid, [(10, 2), (5, 0)])  # 有倒袋记录后锁定
    assert "已锁定" in r.get_data(as_text=True)


def test_reset_case(client):
    cid = new_case(client, "重置")
    set_bags(client, cid, [(10, 2), (0, 0)])
    add_op(client, cid, 1, 2, 5)
    r = client.post(f"/case/{cid}/reset", follow_redirects=True)
    assert "已清空" in r.get_data(as_text=True)
    assert results(client, cid) == []


# ---------------------------------------------------------------------------
# 旧单矛盾与撤回修复
# ---------------------------------------------------------------------------

import sqlite3  # noqa: E402

import db as dbmod  # noqa: E402


def raw_measurement(cid, step, bag, wrong, status="active"):
    """绕过应用校验直接写库，模拟旧版本/人工留下的历史补记。"""
    conn = sqlite3.connect(dbmod.db_path())
    try:
        cur = conn.execute(
            "INSERT INTO measurements(case_id, after_step, bag_no, wrong, status) "
            "VALUES (?,?,?,?,?)",
            (cid, step, bag, wrong, status),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def measurement_row(mid):
    conn = sqlite3.connect(dbmod.db_path())
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM measurements WHERE id=?", (mid,)).fetchone()
    finally:
        conn.close()


def seed_pair_conflict(client, third=None):
    """建一份“1号倒30粒到2号”的单，并直接写入一对互斥清点。

    m1=(第1步后, 1号, 0)：倒出的 30 粒带走全部 10 个错种 => 2 号必为 10；
    m2=(第1步后, 2号, 3)：与 m1 互斥（历史旧单里两条都在）。
    third 可选追加一条原始补记 id 并返回其 id。
    """
    cid = new_case(client, "旧单-两笔矛盾清点")
    set_bags(client, cid, [(100, 10), (0, 0)])
    add_op(client, cid, 1, 2, 30)
    m1 = raw_measurement(cid, 1, 1, 0)
    m2 = raw_measurement(cid, 1, 2, 3)
    m3 = raw_measurement(cid, 0, 2, 0) if third else None
    return cid, m1, m2, m3


def withdraw(client, cid, ids, field="withdraw_ids"):
    data = {field: [str(i) for i in ids]} if ids else {}
    return client.post(f"/case/{cid}/measurements/withdraw", data=data, follow_redirects=True)


def test_legacy_conflict_page_and_json_still_open(client):
    cid, m1, m2, _ = seed_pair_conflict(client)

    page = client.get(f"/case/{cid}")
    assert page.status_code == 200  # 旧单页面不再 500
    html = page.get_data(as_text=True)
    assert "互相矛盾" in html and "暂停放行" in html
    assert "错种下限" not in html  # 矛盾时不渲染结果表
    assert f'name="withdraw_ids" value="{m2}"' in html
    assert f'name="withdraw_ids" value="{m1}"' in html
    assert '<span class="num">0</span>' in html and '<span class="num">3</span>' in html
    assert "冲突疑似" in html  # 成对矛盾被定位并高亮

    r = client.get(f"/case/{cid}/results.json")
    assert r.status_code == 200  # JSON 不再 500
    payload = r.get_json()
    assert payload["conflict"] is True
    assert payload["release_suspended"] is True
    assert payload["results"] == []
    assert set(payload["conflicting_measurement_ids"]) == {m1, m2}
    assert "矛盾" in payload["reason"]


def test_withdraw_wrong_record_recovers_old_case(client):
    cid, m1, m2, _ = seed_pair_conflict(client)

    r = withdraw(client, cid, [m2])  # 纸本核对：2号错种应为 10，m2=3 填错
    html = r.get_data(as_text=True)
    assert "已撤回 1 条补记" in html
    assert f"#{m2}" in html and "原错种数与步号均保留" in html

    row = measurement_row(m2)
    assert row["status"] == "withdrawn"
    assert row["withdrawn_at"]  # 留痕时间
    assert row["wrong"] == 3 and row["after_step"] == 1  # 原数与步号保留

    payload = client.get(f"/case/{cid}/results.json").get_json()
    assert payload["conflict"] is False and payload["release_suspended"] is False
    by_bag = {x["bag"]: x for x in payload["results"]}
    assert (by_bag[1]["min_wrong"], by_bag[1]["max_wrong"]) == (0, 0)
    assert by_bag[1]["releasable"] is True
    assert (by_bag[2]["min_wrong"], by_bag[2]["max_wrong"]) == (10, 10)
    assert by_bag[2]["releasable"] is False

    html = client.get(f"/case/{cid}").get_data(as_text=True)
    assert "已撤回" in html
    assert f'<span class="num">3</span>' in html  # 原值仍展示
    assert f'name="withdraw_ids" value="{m2}"' not in html  # 已撤回不可再勾选
    assert f'name="withdraw_ids" value="{m1}"' in html

    # 恢复后可补记正确清点；校验只认有效记录
    r = measure(client, cid, 1, 2, 10)
    assert "已补记" in r.get_data(as_text=True)
    # 与仍有效的 m1=(1步,1号,0) 抵触的补记依旧被退回
    r = measure(client, cid, 1, 1, 5)
    assert "相抵触" in r.get_data(as_text=True)
    rows = results(client, cid)
    assert rows[0]["bag"] == 2 and (rows[0]["min_wrong"], rows[0]["max_wrong"]) == (10, 10)


def test_withdraw_that_leaves_conflict_rejects_whole_batch(client):
    cid, m1, m2, m3 = seed_pair_conflict(client, third=True)

    # 只撤回无关的第三条：矛盾对 m1/m2 仍在 => 整次撤回不生效
    r = withdraw(client, cid, [m3])
    html = r.get_data(as_text=True)
    assert "整次撤回未生效" in html and "仍有矛盾" in html
    assert measurement_row(m3)["status"] == "active"
    assert measurement_row(m1)["status"] == "active"
    assert measurement_row(m2)["status"] == "active"

    # 批次里混入已不存在的 id（疑似清空/陈旧页面）=> 整批不生效
    r = withdraw(client, cid, [m2, 999999])
    assert "已不存在" in r.get_data(as_text=True)
    assert measurement_row(m2)["status"] == "active"

    # 空勾选与非法编号
    r = withdraw(client, cid, [])
    assert "请先在补记清单中勾选" in r.get_data(as_text=True)
    r = client.post(
        f"/case/{cid}/measurements/withdraw",
        data={"withdraw_ids": "abc"},
        follow_redirects=True,
    )
    assert "无效的补记编号" in r.get_data(as_text=True)

    # 正确撤回 m2 后恢复；再重复撤回 m2 必须失败且不改变状态
    r = withdraw(client, cid, [m2])
    assert "已撤回 1 条补记" in r.get_data(as_text=True)
    r = withdraw(client, cid, [m2])
    html = r.get_data(as_text=True)
    assert "整次撤回未生效" in html and "此前已标记为“已撤回”" in html
    assert measurement_row(m2)["status"] == "withdrawn"
    assert measurement_row(m1)["status"] == "active"
    payload = client.get(f"/case/{cid}/results.json").get_json()
    assert payload["conflict"] is False


def test_withdraw_batch_with_already_withdrawn_id_rejects_all(client):
    cid, m1, m2, _ = seed_pair_conflict(client)
    assert "已撤回" in withdraw(client, cid, [m2]).get_data(as_text=True)

    # 混合批次：一条已撤回 + 一条有效 => 整次撤回不生效，m1 仍有效
    r = withdraw(client, cid, [m1, m2])
    assert "不能重复撤回" in r.get_data(as_text=True)
    assert measurement_row(m1)["status"] == "active"
    assert measurement_row(m2)["status"] == "withdrawn"

    # 兼容别名路由与 ids 字段名：m1 单独撤回成功，两条均已留档撤回
    r = client.post(
        f"/case/{cid}/withdraw",
        data={"ids": str(m1)},
        follow_redirects=True,
    )
    assert "已撤回 1 条补记" in r.get_data(as_text=True)
    assert measurement_row(m1)["status"] == "withdrawn"
    payload = client.get(f"/case/{cid}/results.json").get_json()
    assert payload["conflict"] is False
    assert {x["bag"] for x in payload["results"]} == {1, 2}


def test_legacy_database_schema_migration(tmp_path, monkeypatch):
    """旧版数据库（measurements 无 status 列）启动时自动迁移，旧单可打开可撤回。"""
    old_db = tmp_path / "old-app.db"
    conn = sqlite3.connect(old_db)
    conn.executescript(
        """
        CREATE TABLE cases (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE bags (
          case_id INTEGER NOT NULL, bag_no INTEGER NOT NULL,
          init_total INTEGER NOT NULL, init_wrong INTEGER NOT NULL,
          PRIMARY KEY (case_id, bag_no)
        );
        CREATE TABLE ops (
          case_id INTEGER NOT NULL, seq INTEGER NOT NULL,
          src INTEGER NOT NULL, dst INTEGER NOT NULL, amount INTEGER NOT NULL,
          PRIMARY KEY (case_id, seq)
        );
        CREATE TABLE measurements (
          id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL,
          after_step INTEGER NOT NULL, bag_no INTEGER NOT NULL, wrong INTEGER NOT NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO cases(id,name) VALUES (1,'迁移旧单');
        INSERT INTO bags(case_id,bag_no,init_total,init_wrong) VALUES (1,1,100,10),(1,2,0,0);
        INSERT INTO ops(case_id,seq,src,dst,amount) VALUES (1,1,1,2,30);
        INSERT INTO measurements(id,case_id,after_step,bag_no,wrong) VALUES
          (1,1,1,1,0),(2,1,1,2,3);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("DATABASE_PATH", str(old_db))
    dbmod.init_db()  # 迁移
    dbmod.init_db()  # 幂等

    conn = sqlite3.connect(old_db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(measurements)")}
    assert {"status", "withdrawn_at"} <= cols
    statuses = {r[0]: r[1] for r in conn.execute("SELECT id, status FROM measurements")}
    assert statuses == {1: "active", 2: "active"}
    conn.close()

    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        r = c.get("/case/1/results.json")
        assert r.status_code == 200
        assert r.get_json()["conflict"] is True
        r = c.post(
            "/case/1/measurements/withdraw",
            data={"withdraw_ids": "2"},
            follow_redirects=True,
        )
        assert "已撤回 1 条补记" in r.get_data(as_text=True)
        payload = c.get("/case/1/results.json").get_json()
        assert payload["conflict"] is False
        by_bag = {x["bag"]: x for x in payload["results"]}
        assert (by_bag[2]["min_wrong"], by_bag[2]["max_wrong"]) == (10, 10)
