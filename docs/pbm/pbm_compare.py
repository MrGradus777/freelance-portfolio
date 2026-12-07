"""PBM compare: сравнение каталога и прайса поставщика.

Принимает два CSV (разделитель ;):
  каталог:      артикул;цена за штуку;остаток в штуках
  прайс:        артикул;название;цена упаковки;штук в упаковке;остаток упаковок

Правила:
  * артикул нормализуется: пробелы убираются, регистр не важен;
  * цена за штуку = цена упаковки / штук в упаковке;
  * остаток в штуках = остаток упаковок * штук в упаковке;
  * полностью идентичные строки прайса считаются один раз;
  * конфликтующие строки (один артикул, разные цена/упаковка) — на проверку;
  * пустая цена, нулевой размер упаковки — на проверку;
  * нулевой остаток допустим, но помечается как недоступный для публикации.

Запуск:
  python pbm_compare.py --catalog catalog.csv --price price.csv [--out report.md]
"""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path


# --------------------------------------------------------------------------- модель

@dataclass
class CatalogRow:
    sku: str
    price: Decimal | None
    stock: int
    raw: str


@dataclass
class PriceRow:
    sku: str
    name: str
    pack_price: Decimal | None
    pack_size: int
    pack_stock: int
    raw: str

    @property
    def unit_price(self) -> Decimal | None:
        if self.pack_price is None or self.pack_size <= 0:
            return None
        return (self.pack_price / Decimal(self.pack_size)).quantize(Decimal("0.01"))

    @property
    def unit_stock(self) -> int | None:
        if self.pack_size <= 0:
            return None
        return self.pack_stock * self.pack_size


@dataclass
class Report:
    new: list[tuple[str, str]] = field(default_factory=list)
    price_changed: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)
    stock_changed: list[tuple[str, int, int]] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    unavailable: list[tuple[str, str]] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)
    duplicates_ignored: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- парсинг

def norm_sku(value: str) -> str:
    return "".join(value.split()).upper()


def to_decimal(value: str) -> Decimal | None:
    text = (value or "").strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def to_int(value: str) -> int | None:
    text = (value or "").strip().replace(" ", "")
    if not text:
        return None
    try:
        return int(Decimal(text))
    except InvalidOperation:
        return None


def read_catalog(path: Path) -> tuple[dict[str, CatalogRow], list[str]]:
    rows: dict[str, CatalogRow] = {}
    problems: list[str] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for number, row in enumerate(csv.reader(fh, delimiter=";"), start=1):
            if not row or not "".join(row).strip():
                continue
            if len(row) < 3:
                problems.append(f"каталог, строка {number}: мало полей ({len(row)})")
                continue
            sku = norm_sku(row[0])
            price = to_decimal(row[1])
            stock = to_int(row[2])
            if stock is None:
                problems.append(f"каталог, строка {number} ({sku}): остаток не число")
                continue
            if sku in rows:
                problems.append(f"каталог, строка {number}: артикул {sku} повторяется")
                continue
            rows[sku] = CatalogRow(sku, price, stock, ";".join(row))
    return rows, problems


def read_price(path: Path) -> tuple[dict[str, PriceRow], Report]:
    """Возвращает лучшую строку на артикул и замечания (конфликты, дубли)."""
    report = Report()
    seen: dict[str, PriceRow] = {}
    conflicts: dict[str, set[str]] = {}

    with path.open(encoding="utf-8-sig", newline="") as fh:
        for number, row in enumerate(csv.reader(fh, delimiter=";"), start=1):
            if not row or not "".join(row).strip():
                continue
            if len(row) < 5:
                report.problems.append(f"прайс, строка {number}: мало полей ({len(row)})")
                continue

            sku = norm_sku(row[0])
            name = row[1].strip()
            pack_price = to_decimal(row[2])
            pack_size = to_int(row[3])
            pack_stock = to_int(row[4])
            raw = ";".join(row)

            if pack_size is None or pack_stock is None:
                report.problems.append(f"прайс, строка {number} ({sku}): упаковка или остаток не число")
                continue
            if pack_size <= 0:
                report.problems.append(
                    f"прайс, строка {number} ({sku}): штук в упаковке = {pack_size}, цену за штуку не посчитать"
                )
                continue
            if pack_price is None:
                report.problems.append(f"прайс, строка {number} ({sku}): пустая цена упаковки")

            candidate = PriceRow(sku, name, pack_price, pack_size, pack_stock, raw)

            if sku not in seen:
                seen[sku] = candidate
                conflicts[sku] = set()
                continue

            prev = seen[sku]
            same = (prev.pack_price, prev.pack_size, prev.pack_stock) == (
                candidate.pack_price, candidate.pack_size, candidate.pack_stock
            )
            if same:
                report.duplicates_ignored.append(f"{sku} (строка {number})")
                continue

            # строки расходятся — фиксируем и оставляем первую до решения человека
            where = "цена" if prev.pack_price != candidate.pack_price else "упаковка/остаток"
            conflicts[sku].add(f"строка {number}: расходится {where} (было {prev.raw} / стало {candidate.raw})")

    for sku, notes in conflicts.items():
        for note in notes:
            report.problems.append(f"прайс ({sku}): конфликт значений — {note}")

    return seen, report


# --------------------------------------------------------------------------- сравнение

def compare(catalog: dict[str, CatalogRow], price: dict[str, PriceRow], report: Report) -> Report:
    for sku, row in price.items():
        old = catalog.get(sku)

        if row.unit_stock == 0:
            report.unavailable.append((sku, f"{row.name}: остаток 0 — публиковать нельзя"))

        if old is None:
            price_text = f"{row.unit_price} ₽/шт" if row.unit_price is not None else "цена под вопросом"
            report.new.append((sku, f"{row.name}: {price_text}, остаток {row.unit_stock} шт"))
            continue

        price_same = old.price is not None and row.unit_price is not None and old.price == row.unit_price
        stock_same = old.stock == row.unit_stock

        if row.unit_price is not None and old.price is not None and old.price != row.unit_price:
            report.price_changed.append((sku, old.price, row.unit_price))
        if not stock_same:
            report.stock_changed.append((sku, old.stock, row.unit_stock))
        if price_same and stock_same:
            report.unchanged.append(f"{sku}: {old.price} ₽/шт, {old.stock} шт")

    missing = [sku for sku in catalog if sku not in price]
    for sku in missing:
        report.problems.append(f"каталог ({sku}): нет в прайсе — цену и наличие подтвердить нечем")

    return report


# --------------------------------------------------------------------------- вывод

def render(report: Report, catalog: dict[str, CatalogRow], price: dict[str, PriceRow]) -> str:
    lines: list[str] = []
    add = lines.append

    add(f"# Сверка каталога и прайса\n")
    add(f"Каталог: {len(catalog)} позиций, прайс: {len(price)} уникальных артикулов.\n")

    add(f"## Новые позиции ({len(report.new)})")
    for sku, text in report.new:
        add(f"- **{sku}** — {text}")

    add(f"\n## Изменилась цена ({len(report.price_changed)})")
    for sku, old, new in report.price_changed:
        arrow = "выросла" if new > old else "снизилась"
        add(f"- **{sku}** — {old} → {new} ₽/шт ({arrow})")

    add(f"\n## Изменилось наличие ({len(report.stock_changed)})")
    for sku, old, new in report.stock_changed:
        add(f"- **{sku}** — {old} → {new} шт")

    add(f"\n## Без изменений ({len(report.unchanged)})")
    for text in report.unchanged:
        add(f"- {text}")

    add(f"\n## Недоступны для публикации ({len(report.unavailable)})")
    for sku, text in report.unavailable:
        add(f"- **{sku}** — {text}")

    add(f"\n## Требуют проверки ({len(report.problems)})")
    for text in report.problems:
        add(f"- {text}")

    if report.duplicates_ignored:
        add(f"\n## Дубли учтены один раз ({len(report.duplicates_ignored)})")
        add("- " + ", ".join(report.duplicates_ignored))

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сверка каталога и прайса поставщика")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--price", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    catalog, catalog_problems = read_catalog(args.catalog)
    price, report = read_price(args.price)
    report.problems = catalog_problems + report.problems
    report = compare(catalog, price, report)

    text = render(report, catalog, price)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"отчёт записан: {args.out}")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
