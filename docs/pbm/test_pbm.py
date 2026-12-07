"""Проверки для pbm_compare: нормализация, конфликты, дубли, нулевой остаток."""

from pathlib import Path
import tempfile

from pbm_compare import compare, read_catalog, read_price, norm_sku, Report


def write(text: str) -> Path:
    tmp = Path(tempfile.mkdtemp()) / "data.csv"
    tmp.write_text(text, encoding="utf-8")
    return tmp


def test_norm_sku():
    assert norm_sku(" pbm-101 ") == "PBM-101"
    assert norm_sku("PBM-101") == "PBM-101"


def test_conflict_goes_to_check():
    catalog, _ = read_catalog(write("PBM-310;1050;4\n"))
    price, report = read_price(write("PBM-310;Цепь;1100;1;5\nPBM-310;Цепь;1180;1;5\n"))
    report = compare(catalog, price, report)
    assert any("конфликт" in p for p in report.problems), report.problems
    # первая строка остаётся рабочей
    assert price["PBM-310"].unit_price == 1100


def test_duplicates_counted_once():
    catalog, _ = read_catalog(write("PBM-101;240;6\n"))
    price, report = read_price(write("PBM-101;Свеча;260;1;9\nPBM-101;Свеча;260;1;9\n"))
    report = compare(catalog, price, report)
    assert len(price) == 1
    assert report.duplicates_ignored, "дубль должен быть отмечен"


def test_zero_stock_marks_unavailable():
    catalog, _ = read_catalog(write("PBM-410;900;3\n"))
    price, report = read_price(write("PBM-410;Колодки;900;1;0\n"))
    report = compare(catalog, price, report)
    assert report.unavailable and report.unavailable[0][0] == "PBM-410"


def test_empty_price_and_zero_pack_go_to_check():
    catalog, _ = read_catalog(write("PBM-520;1450;2\n"))
    price, report = read_price(write("PBM-520;Звезда;;1;3\nPBM-820;Рычаг;300;0;3\n"))
    report = compare(catalog, price, report)
    text = " ".join(report.problems)
    assert "пустая цена" in text
    assert "штук в упаковке = 0" in text


def test_pack_price_recalculated_to_unit():
    catalog, _ = read_catalog(write("PBM-205;220;2\n"))
    price, report = read_price(write("PBM-205;Трос;2400;10;2\n"))
    report = compare(catalog, price, report)
    # 2400 за упаковку из 10 штук = 240 за штуку, остаток 2 упаковки = 20 штук
    assert price["PBM-205"].unit_price == 240
    assert price["PBM-205"].unit_stock == 20
    assert report.price_changed and report.stock_changed


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("\nвсе проверки прошли")
