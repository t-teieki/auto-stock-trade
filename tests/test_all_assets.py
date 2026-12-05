import importlib.util

import numpy as np
import pytest

from auto_stock_trade import PROJECT_ROOT

spec = importlib.util.spec_from_file_location(
    "all_assets", PROJECT_ROOT / "scripts" / "experiments" / "all_assets.py"
)
aa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aa)

W = np.array


def test_simulate_costs_and_rebalance():
    px = W([[100.0, 100.0], [200.0, 100.0], [200.0, 100.0]])
    tg = [W([0.5, 0.5]), W([0.5, 0.5]), None]
    eq, _ = aa.simulate(tg, px, W([0.0, 0.0]), W([2020, 2020, 2020]), False)
    assert eq.tolist() == pytest.approx([1.0, 1.5, 1.5])
    eq, _ = aa.simulate([W([1.0, 0.0]), None, None], px, W([0.01, 0.0]), W([2020] * 3), False)
    # 1 を払って手数料1%分だけ少なく買える
    assert eq[1] == pytest.approx(0.99 * 2)


def test_simulate_tax_on_final_sale():
    px = W([[100.0], [200.0]])
    _, fin = aa.simulate([W([1.0]), None], px, W([0.0]), W([2020, 2020]), True)
    assert fin == pytest.approx(2 - aa.TAX * 1)


def test_simulate_tax_uses_loss_carryforward():
    # 1年目に半減した損失を確定、2年目に2倍にした利益と相殺 → 税は0
    px = W([[100.0, 100.0], [50.0, 100.0], [50.0, 200.0]])
    tg = [W([1.0, 0.0]), W([0.0, 1.0]), None]
    _, fin = aa.simulate(tg, px, W([0.0, 0.0]), W([2020, 2020, 2021]), True)
    assert fin == pytest.approx(1.0)


def test_walk_forward_uses_only_past():
    years = W([2019] * 12 + [2020] * 12 + [2021] * 12)
    # A は2020年まで良く、2021年に崩れる。B は逆
    a = np.r_[np.linspace(1, 2, 24), np.linspace(2, 1, 12)]
    b = np.r_[np.linspace(2, 1, 24), np.linspace(1, 3, 12)]
    configs = {"A": [W([1.0, 0.0])] * 36, "B": [W([0.0, 1.0])] * 36}
    _, chosen, first = aa.walk_forward(
        configs, {"A": a, "B": b}, years, 2021, lambda e: e[-1] / e[0]
    )
    assert first == 24 and chosen == {2021: "A"}
