"""Flask 核对页：豆种混装后各袋错种数范围核对。"""
import os
import sqlite3

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

import db as dbmod
from solver import (
    MAX_BAGS,
    MAX_OPS,
    Measurement,
    Model,
    Op,
    consistency_report,
    compute_results,
)


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "seedcheck-dev-key")
    dbmod.init_db()
    app.teardown_appcontext(dbmod.close_db)

    def parse_int(raw, field, errors, lo=None, hi=None):
        try:
            v = int(str(raw).strip())
        except (TypeError, ValueError):
            errors.append(f"{field}必须是整数。")
            return None
        if lo is not None and v < lo:
            errors.append(f"{field}不能小于 {lo}。")
            return None
        if hi is not None and v > hi:
            errors.append(f"{field}不能大于 {hi}。")
            return None
        return v

    def load_case_or_404(cid):
        db = dbmod.get_db()
        case = db.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        if case is None:
            abort(404)
        bags = {
            r["bag_no"]: (r["init_total"], r["init_wrong"])
            for r in db.execute(
                "SELECT * FROM bags WHERE case_id=? ORDER BY bag_no", (cid,)
            )
        }
        ops = [
            Op(r["src"], r["dst"], r["amount"])
            for r in db.execute(
                "SELECT * FROM ops WHERE case_id=? ORDER BY seq", (cid,)
            )
        ]
        ms_rows = db.execute(
            "SELECT * FROM measurements WHERE case_id=? ORDER BY id", (cid,)
        ).fetchall()
        # 只有 status='active' 的补记参与核算、放行与校验；
        # 已撤回的记录仍随 ms_rows 传给页面展示（保留原数与步号）。
        ms = [
            Measurement(r["after_step"], r["bag_no"], r["wrong"], mid=r["id"])
            for r in ms_rows
            if r["status"] == "active"
        ]
        return case, bags, ops, ms, ms_rows

    @app.get("/")
    def index():
        db = dbmod.get_db()
        cases = db.execute(
            """
            SELECT c.*,
              (SELECT COUNT(*) FROM bags  b WHERE b.case_id = c.id) AS bag_count,
              (SELECT COUNT(*) FROM ops   o WHERE o.case_id = c.id) AS op_count,
              (SELECT COUNT(*) FROM measurements m WHERE m.case_id = c.id) AS ms_count,
              (SELECT COUNT(*) FROM measurements m
                 WHERE m.case_id = c.id AND m.status = 'withdrawn') AS withdrawn_count
            FROM cases c ORDER BY c.id DESC
            """
        ).fetchall()
        return render_template("index.html", cases=cases)

    @app.post("/cases")
    def create_case():
        name = (request.form.get("name") or "").strip() or "未命名核对单"
        db = dbmod.get_db()
        cur = db.execute("INSERT INTO cases(name) VALUES (?)", (name,))
        db.commit()
        return redirect(url_for("case_page", cid=cur.lastrowid))

    @app.get("/case/<int:cid>")
    def case_page(cid):
        case, bags, ops, ms, ms_rows = load_case_or_404(cid)
        model = Model(bags, ops, ms) if bags else None
        # 矛盾旧单也必须能打开：先做不抛异常的一致性诊断，矛盾时不给结果表，
        # 由页面标明冲突并暂停放行，等待志愿者勾选撤回。
        report = consistency_report(model) if model is not None else {
            "ok": True,
            "reason": None,
            "suspect_mids": [],
            "pair": None,
        }
        conflict = not report["ok"]
        results = None
        if model is not None and not conflict:
            results = compute_results(model)
        # 只要存在过倒袋或任何补记（含已撤回，仍留档），初始数据就锁定。
        locked = bool(ops) or bool(ms_rows)
        prefill = {
            i: {"total": bags[i][0], "wrong": bags[i][1]} if i in bags else None
            for i in range(1, MAX_BAGS + 1)
        }
        bag_rows = [
            {"no": i, "total": bags[i][0], "wrong": bags[i][1]} for i in sorted(bags)
        ]
        suspect_ids = set(report.get("suspect_mids") or [])
        ms_view = [
            {
                "id": r["id"],
                "step": r["after_step"],
                "bag": r["bag_no"],
                "wrong": r["wrong"],
                "status": r["status"],
                "withdrawn_at": r["withdrawn_at"],
                "created_at": r["created_at"],
                "suspect": r["id"] in suspect_ids,
            }
            for r in ms_rows
        ]
        active_ms_count = sum(1 for m in ms_view if m["status"] == "active")
        withdrawn_ms_count = len(ms_view) - active_ms_count
        return render_template(
            "case.html",
            case=case,
            bags=bags,
            bag_rows=bag_rows,
            prefill=prefill,
            ops=ops,
            ms_view=ms_view,
            active_ms_count=active_ms_count,
            withdrawn_ms_count=withdrawn_ms_count,
            results=results,
            conflict=conflict,
            conflict_reason=report["reason"],
            suspect_ids=suspect_ids,
            locked=locked,
            max_bags=MAX_BAGS,
            max_ops=MAX_OPS,
        )

    @app.post("/case/<int:cid>/bags")
    def save_bags(cid):
        case, bags, ops, ms, ms_rows = load_case_or_404(cid)
        if ops or ms_rows:
            flash("已有倒袋或补记记录（含已撤回留档），初始数据已锁定；如需重来请点“清空重填”。", "error")
            return redirect(url_for("case_page", cid=cid))
        errors = []
        parsed = {}
        for i in range(1, MAX_BAGS + 1):
            raw_t = (request.form.get(f"total_{i}") or "").strip()
            raw_w = (request.form.get(f"wrong_{i}") or "").strip()
            if not raw_t and not raw_w:
                continue
            t = parse_int(raw_t, f"第{i}袋总粒数", errors, lo=0)
            w = parse_int(raw_w, f"第{i}袋错种数", errors, lo=0)
            if t is not None and w is not None:
                if w > t:
                    errors.append(f"第{i}袋错种数不能超过总粒数。")
                else:
                    parsed[i] = (t, w)
        if parsed and sorted(parsed) != list(range(1, len(parsed) + 1)):
            errors.append("袋号必须从第 1 袋开始连续填写，中间不能留空行。")
        if not parsed:
            errors.append("至少填写一只袋。")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("case_page", cid=cid))
        db = dbmod.get_db()
        db.execute("DELETE FROM bags WHERE case_id=?", (cid,))
        db.executemany(
            "INSERT INTO bags(case_id, bag_no, init_total, init_wrong) VALUES (?,?,?,?)",
            [(cid, i, t, w) for i, (t, w) in sorted(parsed.items())],
        )
        db.commit()
        flash(f"已保存 {len(parsed)} 只袋的初始数据。", "ok")
        return redirect(url_for("case_page", cid=cid))

    @app.post("/case/<int:cid>/ops")
    def add_op(cid):
        case, bags, ops, ms, _ = load_case_or_404(cid)
        if not bags:
            flash("请先保存袋子初始数据。", "error")
            return redirect(url_for("case_page", cid=cid))
        if len(ops) >= MAX_OPS:
            flash(f"最多登记 {MAX_OPS} 次倒袋。", "error")
            return redirect(url_for("case_page", cid=cid))
        errors = []
        src = parse_int(request.form.get("src"), "来源袋号", errors)
        dst = parse_int(request.form.get("dst"), "目标袋号", errors)
        amount = parse_int(request.form.get("amount"), "倒粒数", errors, lo=1)
        if not errors:
            if src not in bags or dst not in bags:
                errors.append("来源袋和目标袋必须是已登记的袋号。")
            elif src == dst:
                errors.append("来源袋和目标袋不能相同。")
            else:
                avail = Model(bags, ops, ms).total_at(src, len(ops))
                if amount > avail:
                    errors.append(
                        f"第{src}袋当前只有 {avail} 粒，倒不出 {amount} 粒。"
                    )
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            db = dbmod.get_db()
            db.execute(
                "INSERT INTO ops(case_id, seq, src, dst, amount) VALUES (?,?,?,?,?)",
                (cid, len(ops) + 1, src, dst, amount),
            )
            db.commit()
            flash(
                f"已登记第 {len(ops) + 1} 次倒袋：第{src}袋 → 第{dst}袋，{amount} 粒。",
                "ok",
            )
        return redirect(url_for("case_page", cid=cid))

    @app.post("/case/<int:cid>/measure")
    def add_measurement(cid):
        case, bags, ops, ms, _ = load_case_or_404(cid)
        if not bags:
            flash("请先保存袋子初始数据。", "error")
            return redirect(url_for("case_page", cid=cid))
        errors = []
        step = parse_int(request.form.get("after_step"), "时点", errors, lo=0, hi=len(ops))
        bag = parse_int(request.form.get("bag"), "袋号", errors)
        wrong = parse_int(request.form.get("wrong"), "错种数", errors, lo=0)
        if not errors and bag not in bags:
            errors.append("该袋号不存在。")
        if not errors:
            model = Model(bags, ops, ms)
            m = Measurement(after_step=step, bag=bag, wrong=wrong)
            limit = model.total_at(bag, step)
            if wrong > limit:
                errors.append(
                    f"第{step}步后第{bag}袋总共只有 {limit} 粒，错种数不可能是 {wrong}。"
                )
            elif not model.is_feasible_with(m):
                errors.append(
                    f"补记与已有记录相抵触（第{step}步后第{bag}袋错种数={wrong} 不成立），"
                    "已退回，原结果保持不变。"
                )
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            db = dbmod.get_db()
            db.execute(
                "INSERT INTO measurements(case_id, after_step, bag_no, wrong) VALUES (?,?,?,?)",
                (cid, step, bag, wrong),
            )
            db.commit()
            flash(
                f"已补记：第{step}步后第{bag}袋错种数 = {wrong}，各袋范围已重算。", "ok"
            )
        return redirect(url_for("case_page", cid=cid))

    @app.post("/case/<int:cid>/reset")
    def reset_case(cid):
        db = dbmod.get_db()
        for table in ("measurements", "ops", "bags"):
            db.execute(f"DELETE FROM {table} WHERE case_id=?", (cid,))
        db.commit()
        flash("已清空该核对单的全部记录，可以重新填写。", "ok")
        return redirect(url_for("case_page", cid=cid))

    @app.get("/case/<int:cid>/results.json")
    def results_json(cid):
        case, bags, ops, ms, ms_rows = load_case_or_404(cid)
        if not bags:
            return jsonify(
                {
                    "case": cid,
                    "conflict": False,
                    "reason": None,
                    "release_suspended": False,
                    "results": [],
                }
            )
        model = Model(bags, ops, ms)
        report = consistency_report(model)
        if not report["ok"]:
            # 矛盾旧单不再 500：明确标出冲突并暂停放行，结果范围留空。
            return jsonify(
                {
                    "case": cid,
                    "conflict": True,
                    "reason": report["reason"],
                    "conflicting_measurement_ids": report["suspect_mids"],
                    "release_suspended": True,
                    "results": [],
                }
            )
        results = compute_results(model)
        return jsonify(
            {
                "case": cid,
                "conflict": False,
                "reason": None,
                "release_suspended": False,
                "results": results,
            }
        )

    def _parse_withdraw_ids():
        """从勾选表单收集补记 id；兼容 withdraw_ids / ids 与单值字段。"""
        raw_values = []
        for field in ("withdraw_ids", "ids", "withdraw_id", "id"):
            raw_values.extend(request.form.getlist(field))
        ids, bad = [], []
        for raw in raw_values:
            try:
                mid = int(str(raw).strip())
            except (TypeError, ValueError):
                bad.append(str(raw))
                continue
            if mid <= 0:
                bad.append(str(raw))
            elif mid not in ids:
                ids.append(mid)
        return ids, bad

    def _measurement_label(row):
        when = "初始时点" if row["after_step"] == 0 else f"第{row['after_step']}次倒袋后"
        return f"补记#{row['id']}（{when}，第{row['bag_no']}袋错种={row['wrong']}）"

    @app.post("/case/<int:cid>/measurements/withdraw")
    @app.post("/case/<int:cid>/withdraw-measurements")
    @app.post("/case/<int:cid>/withdraw")
    def withdraw_measurements(cid):
        """志愿者对照纸本勾选填错的补记，整批撤回。

        只有全部前置校验与“撤回后剩余记录仍自洽”通过时才写库；
        任一条件不满足则整次撤回不生效（不更新任何行）并说明原因。
        被撤回的补记保留原错种数与步号，仅把 status 置为 withdrawn。
        """
        case, bags, ops, active_ms, ms_rows = load_case_or_404(cid)
        ids, bad = _parse_withdraw_ids()
        if bad:
            flash(f"撤回请求含无效的补记编号 {bad}，整次撤回未生效，没有记录被改动。", "error")
            return redirect(url_for("case_page", cid=cid))
        if not ids:
            flash("请先在补记清单中勾选需要撤回的填错记录，再点“撤回勾选的补记”。", "error")
            return redirect(url_for("case_page", cid=cid))

        rows_by_id = {r["id"]: r for r in ms_rows}

        # 前置条件一：所选记录必须仍属于本核对单且存在（未被“清空重填”等删掉）。
        missing = [mid for mid in ids if mid not in rows_by_id]
        if missing:
            flash(
                "整次撤回未生效：所选补记 "
                + "、".join(f"#{mid}" for mid in missing)
                + " 已不存在（核对单可能已被“清空重填”或记录已被清除）。请刷新核对页后重新勾选。",
                "error",
            )
            return redirect(url_for("case_page", cid=cid))

        # 前置条件二：不能重复撤回已经标为“已撤回”的记录。
        already = [rows_by_id[mid] for mid in ids if rows_by_id[mid]["status"] == "withdrawn"]
        if already:
            labels = "；".join(_measurement_label(r) for r in already)
            flash(
                f"整次撤回未生效：{labels} 此前已标记为“已撤回”，不能重复撤回。"
                "其余勾选也未改动。",
                "error",
            )
            return redirect(url_for("case_page", cid=cid))

        selected = set(ids)
        remaining_rows = [
            r for r in ms_rows if r["status"] == "active" and r["id"] not in selected
        ]
        remaining_ms = [
            Measurement(r["after_step"], r["bag_no"], r["wrong"], mid=r["id"])
            for r in remaining_rows
        ]

        # 前置条件三：撤回生效后，余下补记必须与初始数和全部倒袋记录相容。
        if bags:
            report = consistency_report(Model(bags, ops, remaining_ms))
            if not report["ok"]:
                flash(
                    "整次撤回未生效：撤回这些记录后，余下补记仍有矛盾——"
                    + report["reason"]
                    + " 请对照纸本重新勾选真正填错的记录（可一次勾选多条）后再撤回。",
                    "error",
                )
                return redirect(url_for("case_page", cid=cid))

        # 全部校验通过：单事务批量置为已撤回（原数、步号保留）。
        db = dbmod.get_db()
        try:
            db.executemany(
                "UPDATE measurements SET status = 'withdrawn', "
                "withdrawn_at = datetime('now', 'localtime') "
                "WHERE case_id = ? AND id = ? AND status = 'active'",
                [(cid, mid) for mid in ids],
            )
            db.commit()
        except sqlite3.Error as exc:  # 写库失败也要保证整批不半生效
            db.rollback()
            flash(f"撤回未生效：数据库写入失败（{exc}），请重试。", "error")
            return redirect(url_for("case_page", cid=cid))

        labels = "、".join(f"#{mid}" for mid in ids)
        flash(
            f"已撤回 {len(ids)} 条补记（{labels}）：原错种数与步号均保留，已标为“已撤回”留档。"
            "核算、放行与后续补记校验从此只使用仍有效的记录。",
            "ok",
        )
        return redirect(url_for("case_page", cid=cid))

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
