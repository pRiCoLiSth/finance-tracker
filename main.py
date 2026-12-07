import base64
import calendar
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
from datetime import datetime, date
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

DB = "finance.db"
STATIC = Path(__file__).parent / "static"

INCOME_CATEGORIES = ["ЗП", "Переводы", "Прочее"]
EXPENSE_CATEGORIES = ["Еда", "Транспорт", "Развлечения", "Маркетплейсы", "Прочее"]


# ===================== БАЗА =====================

def init_db():
    conn = sqlite3.connect(DB)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            kind TEXT NOT NULL,
            amount REAL NOT NULL,
            category TEXT NOT NULL,
            description TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS limits (
            category TEXT NOT NULL,
            period TEXT NOT NULL,
            amount REAL NOT NULL,
            UNIQUE(category, period)
        );
        CREATE TABLE IF NOT EXISTS imports (
            file_hash TEXT PRIMARY KEY,
            filename TEXT,
            imported_at TEXT
        );
    """)
    conn.commit()
    conn.close()


# ===================== ОПЕРАЦИИ =====================

def _validate_tx(kind, amount, category, date_str):
    if kind not in ("income", "expense"):
        raise ValueError("Тип должен быть 'income' или 'expense'")

    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"Сумма не число: {amount}")

    # Проверка на бесконечность и NaN (не число)
    if math.isnan(amount) or math.isinf(amount):
        raise ValueError(f"Сумма не может быть бесконечной или NaN: {amount}")

    if amount <= 0:
        raise ValueError(f"Сумма должна быть больше 0: {amount}")

    category = str(category).strip()
    if not category:
        raise ValueError("Категория не может быть пустой")

    # Проверка реальности даты
    try:
        dt = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        # Отсекаем нереальные года (например, 0001 или 9999)
        if dt.year < 1900 or dt.year > 2100:
            raise ValueError("Год вне допустимого диапазона (1900-2100)")
    except ValueError as e:
        raise ValueError(f"Ошибка в дате '{date_str}': несуществующая дата или неверный формат. ({e})")

    return amount, category, str(date_str)[:10]


def add_transaction(date, kind, amount, category, description=""):
    amount, category, date = _validate_tx(kind, amount, category, date)
    conn = sqlite3.connect(DB)

    # Проверка на дубликат: ищем точно такую же операцию
    existing = conn.execute(
        "SELECT id FROM transactions WHERE date=? AND kind=? AND amount=? AND category=? AND description=?",
        (date, kind, amount, category, description or "")
    ).fetchone()

    if existing:
        conn.close()
        return None  # Сигнал о том, что операция уже есть

    cur = conn.execute(
        "INSERT INTO transactions (date, kind, amount, category, description) "
        "VALUES (?, ?, ?, ?, ?)",
        (date, kind, amount, category, description or ""),
    )
    new_id = cur.lastrowid
    conn.commit()
    conn.close()
    return new_id


def update_transaction(id, date, kind, amount, category, description=""):
    amount, category, date = _validate_tx(kind, amount, category, date)
    conn = sqlite3.connect(DB)
    cur = conn.execute(
        "UPDATE transactions SET date=?, kind=?, amount=?, category=?, description=? "
        "WHERE id=?",
        (date, kind, amount, category, description or "", id),
    )
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise ValueError(f"Операция id={id} не найдена")


def delete_transaction(id):
    conn = sqlite3.connect(DB)
    cur = conn.execute("DELETE FROM transactions WHERE id=?", (id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise ValueError(f"Операция id={id} не найдена")


def delete_all_transactions():
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM transactions")
    conn.execute("DELETE FROM imports")  # <--- ДОБАВЛЕНА ЭТА СТРОКА
    conn.commit()
    conn.close()


def list_transactions(period=""):
    conn = sqlite3.connect(DB)
    sql = ("SELECT id, date, kind, amount, category, description FROM transactions ")
    args = ()
    if period:
        sql += "WHERE date LIKE ? "
        args = (period + "%",)
    sql += "ORDER BY date DESC, id DESC"
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [
        {"id": r[0], "date": r[1], "kind": r[2], "amount": r[3],
         "category": r[4], "description": r[5]}
        for r in rows
    ]


def calc_pnl(period=""):
    conn = sqlite3.connect(DB)
    sql = "SELECT kind, SUM(amount) FROM transactions "
    args = ()
    if period:
        sql += "WHERE date LIKE ? "
        args = (period + "%",)
    sql += "GROUP BY kind"
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    d = dict(rows)
    income = d.get("income", 0) or 0
    expense = d.get("expense", 0) or 0
    return {"income": income, "expense": expense, "profit": income - expense}


# ===================== ЛИМИТЫ =====================

def set_limit(category, period, amount):
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise ValueError("Лимит должен быть числом")
    if amount <= 0:
        raise ValueError("Лимит должен быть больше 0")
    if not category or not str(category).strip():
        raise ValueError("Категория не может быть пустой")
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        raise ValueError("Период должен быть YYYY-MM")
    conn = sqlite3.connect(DB)
    conn.execute(
        "INSERT OR REPLACE INTO limits (category, period, amount) VALUES (?, ?, ?)",
        (str(category).strip(), period, amount),
    )
    conn.commit()
    conn.close()


def delete_limit(category, period):
    conn = sqlite3.connect(DB)
    cur = conn.execute(
        "DELETE FROM limits WHERE category=? AND period=?", (category, period)
    )
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise ValueError(f"Лимит '{category}' за {period} не найден")


def delete_all_limits():
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM limits")
    conn.commit()
    conn.close()


def check_limits(period):
    conn = sqlite3.connect(DB)
    limits = conn.execute(
        "SELECT category, amount FROM limits WHERE period=? ORDER BY category",
        (period,),
    ).fetchall()
    result = []
    for cat, lim in limits:
        spent = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM transactions "
            "WHERE kind='expense' AND category=? AND date LIKE ?",
            (cat, period + "%"),
        ).fetchone()[0]
        result.append({
            "category": cat, "limit": lim, "spent": spent,
            "exceeded": spent > lim,
        })
    conn.close()
    return result


# ===================== СТАТИСТИКА =====================

def category_stats(period, kind):
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT category, SUM(amount) FROM transactions "
        "WHERE kind=? AND date LIKE ? GROUP BY category ORDER BY SUM(amount) DESC",
        (kind, period + "%"),
    ).fetchall()
    conn.close()
    return rows


def daily_stats(period, kind):
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT substr(date, 9, 2) as day, SUM(amount) FROM transactions "
        "WHERE kind=? AND date LIKE ? GROUP BY day ORDER BY day",
        (kind, period + "%"),
    ).fetchall()
    conn.close()

    year, month = int(period[:4]), int(period[5:7])
    days_in_month = calendar.monthrange(year, month)[1]

    d = {str(i).zfill(2): 0 for i in range(1, days_in_month + 1)}
    for day, total in rows:
        d[day] = total

    return [{"day": k, "total": v} for k, v in d.items()]


def monthly_stats(kind, count=6):
    today = date.today()
    months = []
    for i in range(count - 1, -1, -1):
        y, m = today.year, today.month - i
        while m <= 0:
            m += 12
            y -= 1
        months.append(f"{y:04d}-{m:02d}")
    conn = sqlite3.connect(DB)
    result = []
    for m in months:
        total = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM transactions "
            "WHERE kind=? AND date LIKE ?", (kind, m + "%"),
        ).fetchone()[0]
        result.append({"month": m, "total": total})
    conn.close()
    return result


def build_chart(labels, values, chart_type, title):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        raise ValueError("Графики требуют matplotlib. Выполните: pip install matplotlib")

    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, ax = plt.subplots(figsize=(10, 5))

    if not labels or not values or sum(values) == 0:
        ax.text(0.5, 0.5, "Нет данных", ha="center", va="center", fontsize=20)
        ax.axis("off")
    else:
        if chart_type == "pie":
            try:
                ax.pie(values, labels=labels, autopct="%1.1f%%", startangle=90)
            except ZeroDivisionError:
                ax.text(0.5, 0.5, "Ошибка данных", ha="center", va="center")
            ax.axis("equal")
        elif chart_type == "line":
            ax.plot(labels, values, marker="o", color="#4a90d9", linewidth=2)
            ax.tick_params(axis="x", rotation=45, labelsize=9)
            ax.grid(True, alpha=0.3)
            ax.set_ylabel("Сумма, ₽")
        else:  # bar
            bars = ax.bar(labels, values, color="#4a90d9")
            ax.tick_params(axis="x", rotation=45, labelsize=9)
            ax.set_ylabel("Сумма, ₽")
            for bar, v in zip(bars, values):
                if v > 0:
                    ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                            f"{v:.0f}", ha="center", va="bottom", fontsize=8)
        ax.set_title(title, fontsize=14)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=100)
    plt.close(fig)
    return buf.getvalue()


# ===================== ИМПОРТ =====================

def _parse_amount(s):
    if s is None:
        return 0.0
    if isinstance(s, (int, float)):
        val = float(s)
        if math.isnan(val) or math.isinf(val):
            return 0.0
        return val

    s = str(s).strip()
    if not s or s in ("-", "—", "–"):
        return 0.0

    if re.fullmatch(r"\d{1,4}[./-]\d{1,2}[./-]\d{2,4}", s):
        return 0.0

    s = re.sub(r"[₽$€\s\xa0]", "", s)
    s = s.replace("р.", "").replace("руб.", "")

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")

    try:
        val = float(s)
        if math.isnan(val) or math.isinf(val):
            return 0.0
        return val
    except ValueError:
        return 0.0


def _parse_date(s):
    s = str(s).strip()[:19]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d",
                "%d.%m.%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Не могу разобрать дату: {s}")


def _detect_csv_dialect(text):
    try:
        return csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        first = text.split("\n", 1)[0]
        counts = {d: first.count(d) for d in ",;\t|"}
        d = max(counts, key=counts.get)
        return csv.excel_tab if d == "\t" else csv.excel


def _rows_to_transactions(header, rows):
    fields = {str(f).lower().strip(): i for i, f in enumerate(header) if f}

    def find(*subs):
        for sub in subs:
            for low, idx in fields.items():
                if sub in low:
                    return idx
        return None

    date_i = find("дата", "date")
    amount_i = find("сумма", "amount")
    debit_i = find("расход", "debit", "списан")
    credit_i = find("приход", "поступлен", "credit")
    cat_i = find("категория", "category")
    desc_i = find("описание", "назначение", "description", "коммент")

    result = []
    for i, row in enumerate(rows, 1):
        if not row or len(row) < 2:
            continue
        try:
            # СПЕЦИАЛЬНО ДЛЯ СБЕРБАНКА (5 колонок: дата, время, категория+описание, сумма, остаток)
            if len(row) >= 4 and isinstance(row[0], str) and "." in row[0]:
                raw_amt = str(row[-2]).strip()
                if re.search(r"[+-]?\d", raw_amt):
                    date_v = _parse_date(row[0].split('\n')[0].split('<br/>')[0].strip())
                    amt = _parse_amount(raw_amt)
                    kind = "income" if "+" in raw_amt else "expense"

                    cat_desc = str(row[2]).split('\n')
                    category = cat_desc[0].strip()
                    description = ' '.join(cat_desc[1:]).strip() if len(cat_desc) > 1 else ""

                    result.append({"date": date_v, "kind": kind, "amount": abs(amt),
                                   "category": category or "Импорт", "description": description})
                    continue

            # ДЛЯ CSV И ДРУГИХ БАНКОВ
            date_v = _parse_date(row[date_i]) if date_i is not None and date_i < len(row) else None
            if not date_v: continue

            if amount_i is not None and amount_i < len(row):
                amt = _parse_amount(row[amount_i])
                kind = "income" if amt >= 0 else "expense"
                amount = abs(amt)
            else:
                debit = _parse_amount(row[debit_i]) if debit_i is not None and debit_i < len(row) else 0
                credit = _parse_amount(row[credit_i]) if credit_i is not None and credit_i < len(row) else 0
                if debit > 0:
                    kind, amount = "expense", debit
                elif credit > 0:
                    kind, amount = "income", credit
                else:
                    continue

            if amount == 0: continue

            category = str(row[cat_i]).strip() if cat_i is not None and cat_i < len(row) and row[cat_i] else ""
            if not category:
                category = "Импорт"
            description = str(row[desc_i]).strip() if desc_i is not None and desc_i < len(row) and row[desc_i] else ""

            result.append(
                {"date": date_v, "kind": kind, "amount": amount, "category": category, "description": description})
        except Exception:
            continue
    return result


def import_csv(text):
    dialect = _detect_csv_dialect(text)
    reader = csv.reader(io.StringIO(text), dialect=dialect)
    rows = [r for r in reader if r]
    if len(rows) < 2:
        raise ValueError("CSV пустой или без данных")
    txs = _rows_to_transactions(rows[0], rows[1:])

    count = 0
    skipped = 0
    errors = []
    for tx in txs:
        try:
            res = add_transaction(**tx)
            if res is None:
                skipped += 1
            else:
                count += 1
        except Exception as e:
            errors.append(f"строка: {e}")

    if skipped > 0:
        errors.append(f"Пропущено дубликатов: {skipped}")

    return count, errors


def import_pdf(raw_bytes):
    try:
        import pdfplumber
    except ImportError:
        raise ValueError("Для PDF нужен pdfplumber. Выполните: pip install pdfplumber")

    txs = []
    errors = []

    # Используем set для защиты от дублей внутри одного файла
    seen = set()

    def add_unique(tx):
        key = (tx['date'], tx['kind'], round(float(tx['amount']), 2), tx['category'], tx['description'])
        if key not in seen:
            seen.add(key)
            txs.append(tx)

    with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
        for page_num, page in enumerate(pdf.pages, 1):
            # 1. Пробуем извлечь таблицы
            tables = page.extract_tables() or []
            for table in tables:
                if not table or len(table) < 2: continue
                try:
                    part = _rows_to_transactions(table[0], table[1:])
                    for tx in part: add_unique(tx)
                except Exception as e:
                    pass

            # 2. ВСЕГДА читаем текст страницы (для Сбера это надежнее)
            text = page.extract_text() or ""
            for line in text.split("\n"):
                line = line.strip()
                if not line: continue

                date_match = re.search(r'(\d{2}\.\d{2}\.?\s?\d{4})', line)
                if not date_match: continue

                amounts = re.findall(r'([+-]?\s?\d{1,3}(?:\s\d{3})*,\d{2})', line)
                if len(amounts) >= 2:
                    amt_str = amounts[-2].replace(' ', '')
                    kind = 'income' if '+' in amt_str else 'expense'
                    amt_val = abs(_parse_amount(amt_str))

                    try:
                        date_v = _parse_date(date_match.group(1).replace(' ', ''))
                    except ValueError:
                        continue

                    desc = line
                    desc = re.sub(r'\d{2}\.\d{2}\.?\s?\d{4}', '', desc)
                    desc = re.sub(r'\d{2}:\d{2}', '', desc)
                    desc = re.sub(r'\d{6}', '', desc)
                    desc = re.sub(r'([+-]?\s?\d{1,3}(?:\s\d{3})*,\d{2})', '', desc)
                    desc = re.sub(r'\s+', ' ', desc).strip()

                    parts = desc.split(' ', 1)
                    category = parts[0] if parts and parts[0] else "Импорт"
                    description = parts[1] if len(parts) > 1 else ""

                    add_unique({
                        'date': date_v, 'kind': kind, 'amount': amt_val,
                        'category': category, 'description': description
                    })

    if not txs:
        raise ValueError("Не удалось извлечь операции из PDF. Убедитесь, что это не скан.")

    count = 0
    skipped = 0
    for tx in txs:
        try:
            res = add_transaction(**tx)
            if res is None:
                skipped += 1
            else:
                count += 1
        except Exception as e:
            errors.append(f"сохранение: {e}")

    if skipped > 0:
        errors.append(f"Пропущено дубликатов: {skipped}")

    return count, errors


def import_file(filename, b64):
    try:
        raw = base64.b64decode(b64)
    except Exception:
        raise ValueError("Не удалось декодировать файл (base64)")

    # Вычисляем уникальный отпечаток файла
    file_hash = hashlib.sha256(raw).hexdigest()
    conn = sqlite3.connect(DB)
    existing = conn.execute("SELECT filename, imported_at FROM imports WHERE file_hash=?", (file_hash,)).fetchone()
    conn.close()

    if existing:
        raise ValueError(f"Этот файл уже был загружен ранее ({existing[0]} в {existing[1]}). Повторная загрузка отменена.")

    name = (filename or "").lower()
    if name.endswith(".csv"):
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp1251"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Не могу определить кодировку файла")
        result = import_csv(text)
    elif name.endswith(".pdf"):
        result = import_pdf(raw)
    else:
        raise ValueError(f"Формат '{filename}' не поддерживается. Используйте CSV или PDF.")

    # Если импорт успешен и есть хотя бы одна операция — запоминаем файл
    count, errors = result
    if count > 0 or not errors:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(DB)
        conn.execute("INSERT OR IGNORE INTO imports (file_hash, filename, imported_at) VALUES (?, ?, ?)", (file_hash, filename, now))
        conn.commit()
        conn.close()

    return result


# ===================== HTTP =====================

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = urlparse(self.path)
        path, query = p.path, {k: v[0] for k, v in parse_qs(p.query).items()}

        if path in ("/", "/index.html"):
            return self._send_file(STATIC / "index.html", "text/html; charset=utf-8")
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            return self._send_file(STATIC / name, self._guess_type(name))

        try:
            if path == "/api/transactions":
                return self._json(200, list_transactions(query.get("period", "")))
            if path == "/api/pnl":
                return self._json(200, calc_pnl(query.get("period", "")))
            if path == "/api/limits":
                return self._json(200, check_limits(query.get("period", "")))
            if path == "/api/categories":
                return self._json(200, {"income": INCOME_CATEGORIES, "expense": EXPENSE_CATEGORIES})
            if path == "/api/chart":
                ctype = query.get("type", "bar")
                mode = query.get("mode", "categories")
                kind = query.get("kind", "expense")
                period = query.get("period", "")
                count = int(query.get("count", 6))
                label = "Расходы" if kind == "expense" else "Поступления"

                if mode == "categories":
                    rows = category_stats(period, kind)
                    labels = [r[0] for r in rows]
                    values = [r[1] for r in rows]
                    title = f"{label} по категориям за {period}"
                elif mode == "days":
                    data = daily_stats(period, kind)
                    labels = [d["day"] for d in data]
                    values = [d["total"] for d in data]
                    title = f"{label} по дням за {period}"
                else:
                    data = monthly_stats(kind, count)
                    labels = [d["month"] for d in data]
                    values = [d["total"] for d in data]
                    title = f"{label} по месяцам"

                png = build_chart(labels, values, ctype, title)
                return self._bytes(200, png, "image/png")
        except Exception as e:
            return self._json(500, {"error": str(e)})

        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError) as e:
            return self._json(400, {"error": f"Невалидный JSON: {e}"})

        try:
            if path == "/api/transactions":
                add_transaction(
                    date=body["date"], kind=body["kind"],
                    amount=body["amount"], category=body["category"],
                    description=body.get("description", ""),
                )
                warnings = []
                if body["kind"] == "expense":
                    period = body["date"][:7]
                    warnings = [w["category"] for w in check_limits(period) if w["exceeded"]]
                return self._json(200, {"ok": True, "warnings": warnings})

            if path == "/api/transactions/update":
                update_transaction(
                    id=int(body["id"]), date=body["date"], kind=body["kind"],
                    amount=body["amount"], category=body["category"],
                    description=body.get("description", ""),
                )
                return self._json(200, {"ok": True})

            if path == "/api/transactions/delete":
                delete_transaction(int(body["id"]))
                return self._json(200, {"ok": True})

            if path == "/api/transactions/delete_all":
                delete_all_transactions()
                return self._json(200, {"ok": True})

            if path == "/api/limits":
                set_limit(category=body["category"], period=body["period"], amount=body["amount"])
                return self._json(200, {"ok": True})

            if path == "/api/limits/delete":
                delete_limit(category=body["category"], period=body["period"])
                return self._json(200, {"ok": True})

            if path == "/api/limits/delete_all":
                delete_all_limits()
                return self._json(200, {"ok": True})

            if path == "/api/import":
                count, errors = import_file(body["filename"], body["content"])
                return self._json(200, {"ok": True, "count": count, "errors": errors})
        except (KeyError, ValueError) as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            return self._json(500, {"error": str(e)})

        return self._json(404, {"error": "not found"})

    def _send_file(self, path, ctype):
        try:
            path = path.resolve()
            if not str(path).startswith(str(STATIC.resolve())):
                return self._json(403, {"error": "forbidden"})
        except OSError:
            return self._json(404, {"error": "not found"})
        if not path.is_file():
            return self._json(404, {"error": "file not found"})
        self._bytes(200, path.read_bytes(), ctype)

    def _json(self, code, obj):
        self._bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _bytes(self, code, data, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _guess_type(self, name):
        if name.endswith(".js"):   return "application/javascript"
        if name.endswith(".css"):  return "text/css"
        if name.endswith(".html"): return "text/html; charset=utf-8"
        return "application/octet-stream"


if __name__ == "__main__":
    init_db()
    print("Открыть в браузере: http://127.0.0.1:8000")
    print("Ctrl+C — остановить")
    ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()