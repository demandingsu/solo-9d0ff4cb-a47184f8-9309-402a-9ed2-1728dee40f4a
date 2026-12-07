"""错种数范围求解：把倒袋过程建模为整数线性规划（MILP）。

模型
----
- 每袋的初始总粒数、初始错种数为已知精确值。
- 第 k 次倒袋从 a_k 倒 n_k 粒到 b_k，其中错种数 x_k 为未知整数，满足：
    0 <= x_k <= n_k                        （倒出的错种不超过倒出的总数）
    x_k <= 倒前 a_k 袋的错种数              （错种不够倒不出）
    n_k - x_k <= 倒前 a_k 袋的好种数        （好种不够也倒不出）
- 各袋各时刻的总粒数完全确定；错种数 = 初始值 + 历次 x_k 的线性组合。
- 补记 = “某步之后某袋错种数 = m” 的等式约束。

对每只袋求最后一步错种数的最小值与最大值（整数解，精确）。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

MAX_BAGS = 12
MAX_OPS = 20


@dataclass
class Op:
    src: int
    dst: int
    amount: int


@dataclass
class Measurement:
    after_step: int  # 0 表示初始状态（任何倒袋之前），k 表示第 k 次倒袋之后
    bag: int
    wrong: int
    mid: int | None = None  # 数据库 measurements.id；仅用于冲突定位/撤回，求解不依赖


class Model:
    """一只核对单（bags + ops + measurements）对应的约束模型。"""

    def __init__(self, init_total_wrong, ops, measurements):
        # init_total_wrong: {袋号: (初始总粒数, 初始错种数)}
        self.bags = sorted(init_total_wrong)
        self.init_total = {i: v[0] for i, v in init_total_wrong.items()}
        self.init_wrong = {i: v[1] for i, v in init_total_wrong.items()}
        self.ops = list(ops)
        self.measurements = list(measurements)
        self.T = len(self.ops)
        # totals[袋号][t] = 第 t 步之后该袋总粒数（确定值）
        self.totals = {i: [0] * (self.T + 1) for i in self.bags}
        for i in self.bags:
            self.totals[i][0] = self.init_total[i]
        for k, op in enumerate(self.ops, start=1):
            for i in self.bags:
                self.totals[i][k] = self.totals[i][k - 1]
            self.totals[op.src][k] -= op.amount
            self.totals[op.dst][k] += op.amount

    def total_at(self, bag, step):
        return self.totals[bag][step]

    def _w_coeffs(self, bag, t):
        """w_bag^t = init_wrong[bag] + coeffs · x，返回 coeffs（长度 T）。"""
        c = np.zeros(self.T)
        for k in range(1, t + 1):
            op = self.ops[k - 1]
            if op.dst == bag:
                c[k - 1] += 1.0
            if op.src == bag:
                c[k - 1] -= 1.0
        return c

    def _build_constraints(self, extra_measurements=()):
        rows, lb, ub = [], [], []
        for k in range(1, self.T + 1):
            op = self.ops[k - 1]
            a = op.src
            e = np.zeros(self.T)
            e[k - 1] = 1.0
            c = self._w_coeffs(a, k - 1)
            # x_k <= w_a^{k-1}  =>  (e_k - c)·x <= init_wrong[a]
            rows.append(e - c)
            lb.append(-np.inf)
            ub.append(self.init_wrong[a])
            # n_k - x_k <= total_a^{k-1} - w_a^{k-1}
            # => (c - e_k)·x <= total_a^{k-1} - n_k - init_wrong[a]
            rows.append(c - e)
            lb.append(-np.inf)
            ub.append(self.totals[a][k - 1] - op.amount - self.init_wrong[a])
        for m in list(self.measurements) + list(extra_measurements):
            if m.after_step == 0:
                continue  # 初始时点的等式在 _solve 中直接核对
            rows.append(self._w_coeffs(m.bag, m.after_step))
            rhs = float(m.wrong - self.init_wrong[m.bag])
            lb.append(rhs)
            ub.append(rhs)
        if not rows:
            return []
        return [LinearConstraint(np.array(rows), np.array(lb), np.array(ub))]

    def _bounds(self):
        lb = np.zeros(self.T)
        ub = np.array([op.amount for op in self.ops], dtype=float)
        return Bounds(lb, ub)

    def _check_step0_measurements(self, extra_measurements=()):
        for m in list(self.measurements) + list(extra_measurements):
            if m.after_step == 0 and m.wrong != self.init_wrong[m.bag]:
                return False
        return True

    def _solve(self, objective, extra_measurements=()):
        """求解 min objective·x。返回 (是否可行, 最优值)。objective 为 None 时仅判可行。"""
        if not self._check_step0_measurements(extra_measurements):
            return False, None
        if self.T == 0:
            return True, 0.0
        c = np.zeros(self.T) if objective is None else objective
        res = milp(
            c=c,
            constraints=self._build_constraints(extra_measurements),
            integrality=np.ones(self.T),
            bounds=self._bounds(),
        )
        if res.status != 0:  # 0=最优；2=不可行；其余按失败处理
            return False, None
        return True, float(res.fun)

    def is_feasible_with(self, measurement):
        """在现有记录基础上追加一条补记，检查是否仍然自洽。"""
        if measurement.wrong < 0:
            return False
        if measurement.wrong > self.total_at(measurement.bag, measurement.after_step):
            return False
        ok, _ = self._solve(None, [measurement])
        return ok

    def bag_range(self, bag):
        """最后一步之后该袋错种数的 (下限, 上限)。"""
        c = self._w_coeffs(bag, self.T)
        ok_lo, v_lo = self._solve(c)
        ok_hi, v_hi = self._solve(-c)
        if not (ok_lo and ok_hi):
            raise RuntimeError("已有记录互相矛盾，模型不可行")
        lo = self.init_wrong[bag] + v_lo
        hi = self.init_wrong[bag] - v_hi
        return int(round(lo)), int(round(hi))


def compute_results(model):
    """各袋当前总粒数与错种数范围，按复查优先级排序（下限高者优先，其次上限高者）。

    仅在 model 全部记录自洽时调用；矛盾时 bag_range 会抛出 RuntimeError，
    调用方应先用 consistency_report 判定。
    """
    rows = []
    for bag in model.bags:
        lo, hi = model.bag_range(bag)
        rows.append(
            {
                "bag": bag,
                "total": model.total_at(bag, model.T),
                "min_wrong": lo,
                "max_wrong": hi,
                "releasable": hi == 0,
            }
        )
    rows.sort(key=lambda r: (-r["min_wrong"], -r["max_wrong"], r["bag"]))
    for idx, r in enumerate(rows, start=1):
        r["priority"] = idx
    return rows


def _step_text(m):
    return "初始（倒袋前）" if m.after_step == 0 else f"第{m.after_step}次倒袋后"


def _measurement_label(m):
    mid = f"补记#{m.mid} " if m.mid is not None else "补记 "
    return f"{mid}{_step_text(m)}第{m.bag}袋错种={m.wrong}"


def consistency_report(model):
    """诊断 model（初始数 + 全部倒袋 + 有效补记）是否自洽。

    与直接调用 compute_results 不同，本函数绝不抛异常：旧单里两笔互相矛盾的
    清点也能得到结构化结论，供核对页/JSON 标明冲突、暂停放行，以及撤回校验
    给出原因。

    返回 dict：
      ok           全部记录是否相容；
      reason       面向志愿者的中文原因（ok 时为 None）；
      suspect_mids 疑似填错、建议对照纸本核查的补记数据库 id 列表；
      pair         能定位到的一对互斥补记 id（无法成对定位时为 None）。
    """
    ms = list(model.measurements)

    # 1) 引用完整性与时点范围（兼容历史脏数据，避免索引异常）。
    for m in ms:
        if m.bag not in model.bags:
            return {
                "ok": False,
                "reason": f"{_measurement_label(m)}引用了未登记的第{m.bag}袋，无法参与核算。",
                "suspect_mids": [m.mid] if m.mid is not None else [],
                "pair": None,
            }
        if not isinstance(m.after_step, int) or m.after_step < 0 or m.after_step > model.T:
            return {
                "ok": False,
                "reason": f"{_measurement_label(m)}的清点时点超出已登记的 {model.T} 次倒袋范围。",
                "suspect_mids": [m.mid] if m.mid is not None else [],
                "pair": None,
            }

    # 2) 初始时点补记必须与袋子初始登记值逐字相等。
    for m in ms:
        if m.after_step == 0 and m.wrong != model.init_wrong[m.bag]:
            return {
                "ok": False,
                "reason": (
                    "初始数据与清点记录冲突："
                    f"{_measurement_label(m)} 与第{m.bag}袋初始登记错种数 "
                    f"{model.init_wrong[m.bag]} 不一致。"
                ),
                "suspect_mids": [m.mid] if m.mid is not None else [],
                "pair": None,
            }

    # 3) 每条补记自身不能超过该袋当时总粒数。
    for m in ms:
        limit = model.total_at(m.bag, m.after_step)
        if m.wrong > limit:
            return {
                "ok": False,
                "reason": (
                    f"{_measurement_label(m)}不可能成立：{_step_text(m)}第{m.bag}袋总共只有 "
                    f"{limit} 粒。"
                ),
                "suspect_mids": [m.mid] if m.mid is not None else [],
                "pair": None,
            }

    # 4) 整体 MILP 可行性。
    ok, _ = model._solve(None)
    if ok:
        return {"ok": True, "reason": None, "suspect_mids": [], "pair": None}

    init_view = {i: (model.init_total[i], model.init_wrong[i]) for i in model.bags}

    def sub_model(records):
        return Model(init_view, list(model.ops), records)

    # 5) 单条即与初始数/倒袋不相容（理论上正常录入会被拦截，旧单可能存在）。
    for m in ms:
        if not sub_model([m])._solve(None)[0]:
            return {
                "ok": False,
                "reason": (
                    f"{_measurement_label(m)}与袋子初始数或全部倒袋记录不相容，模型无解。"
                    "请对照纸本核对该条补记后撤回。"
                ),
                "suspect_mids": [m.mid] if m.mid is not None else [],
                "pair": None,
            }

    # 6) 成对定位互相矛盾的清点（典型旧单：两笔互斥清点同时在单上）。
    for i in range(len(ms)):
        for j in range(i + 1, len(ms)):
            mi, mj = ms[i], ms[j]
            if not sub_model([mi, mj])._solve(None)[0]:
                return {
                    "ok": False,
                    "reason": (
                        "两笔清点互相矛盾，无法同时成立："
                        f"{_measurement_label(mi)}；{_measurement_label(mj)}。"
                        "结合袋子初始数与全部倒袋记录，错种流向不存在满足两者的分法。"
                        "请对照纸本确认哪一条填错，勾选后撤回；撤回后余下记录必须全部相容。"
                    ),
                    "suspect_mids": [x.mid for x in (mi, mj) if x.mid is not None],
                    "pair": (mi.mid, mj.mid) if mi.mid is not None and mj.mid is not None else None,
                }

    # 7) 多条记录共同导致无解（不存在单一矛盾对）。
    return {
        "ok": False,
        "reason": (
            "全部有效补记合在一起与初始数、倒袋记录不相容（可能是三条及以上记录共同冲突）。"
            "请对照纸本逐条核对并勾选填错的补记撤回，直到余下记录自洽。"
        ),
        "suspect_mids": [m.mid for m in ms if m.mid is not None],
        "pair": None,
    }


def safe_results(model):
    """供网页/JSON 使用：返回 (report, rows)。矛盾时 rows 为 None。"""
    report = consistency_report(model)
    if not report["ok"]:
        return report, None
    return report, compute_results(model)
