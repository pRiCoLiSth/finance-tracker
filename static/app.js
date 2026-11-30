const $ = id => document.getElementById(id);

let txCache = {};
let limitCache = {};

// ===== утилиты =====

async function api(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
}

const escapeHtml = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function getLastCategory(kind) {
    return localStorage.getItem(`last_cat_${kind}`) || "Прочее";
}
function setLastCategory(kind, value) {
    if (value) localStorage.setItem(`last_cat_${kind}`, value);
}

function setCategoryValue(select, other, value) {
    const opts = Array.from(select.options).map(o => o.value).filter(v => v !== "__other__");
    if (opts.includes(value)) {
        select.value = value;
        other.style.display = "none";
        other.value = "";
    } else if (value) {
        select.value = "__other__";
        other.style.display = "inline-block";
        other.value = value;
    } else {
        select.value = "Прочее";
        other.style.display = "none";
        other.value = "";
    }
}

function readCategory(form) {
    const select = form.querySelector('[name="category"]');
    const other = form.querySelector('[name="category_other"]');
    if (!select || !other) return form.querySelector('[name="category"]').value.trim();
    if (select.value === "__other__") {
        const v = other.value.trim();
        if (!v) throw new Error("Введите свою категорию");
        return v;
    }
    return select.value;
}

// ===== отрисовка =====

async function refresh(flashCategory) {
    const period = $("period").value;
    $("error").textContent = "";
    try {
        const pnl = await api(`/api/pnl?period=${period}`);
        $("income").textContent = pnl.income.toFixed(2);
        $("expense").textContent = pnl.expense.toFixed(2);
        $("profit").textContent = pnl.profit.toFixed(2);

        const txs = await api(`/api/transactions?period=${period}`);
        txCache = {};
        $("rows").innerHTML = txs.length ? txs.map(t => {
            txCache[t.id] = t;
            return `<tr>
                <td>${t.date}</td>
                <td>${t.kind === "income" ? "Поступление" : "Расход"}</td>
                <td>${t.amount.toFixed(2)}</td>
                <td>${escapeHtml(t.category)}</td>
                <td>${escapeHtml(t.description || "")}</td>
                <td>
                    <button class="btn-small" onclick="openEdit(${t.id})">Изменить</button>
                    <button class="btn-small btn-del" onclick="delTx(${t.id})">Удалить</button>
                </td>
            </tr>`;
        }).join("") : "<tr><td colspan=6><em>Нет операций</em></td></tr>";

        const limits = await api(`/api/limits?period=${period}`);
        limitCache = {};
        $("limits-list").innerHTML = limits.length ? limits.map(l => {
            limitCache[l.category] = l;
            return `<div class="limit-item ${l.exceeded ? "exceeded" : ""}"
                         data-category="${escapeHtml(l.category)}">
                <span><strong>${escapeHtml(l.category)}</strong>:
                    ${l.spent.toFixed(2)} / ${l.limit.toFixed(2)}
                    ${l.exceeded ? " ⚠ ПРЕВЫШЕН" : ""}</span>
                <span>
                    <button class="btn-small" onclick="editLimit('${escapeHtml(l.category)}')">Изменить</button>
                    <button class="btn-small btn-del" onclick="delLimit('${escapeHtml(l.category)}')">Удалить</button>
                </span>
            </div>`;
        }).join("") : "<em>Лимитов на период нет</em>";

        if (flashCategory) {
            document.querySelectorAll(`.limit-item[data-category="${CSS.escape(flashCategory)}"]`)
                .forEach(el => {
                    el.classList.add("exceeded");
                    setTimeout(() => el.classList.remove("exceeded"), 2000);
                });
        }

        // Автообновление графика
        updateStats();

    } catch (e) {
        $("error").textContent = "Ошибка: " + e.message;
    }
}

// ===== формы добавления =====

function setupForm(form, kind) {
    const select = form.querySelector('[name="category"]');
    const other = form.querySelector('[name="category_other"]');
    setCategoryValue(select, other, getLastCategory(kind));

    select.addEventListener("change", () => {
        other.style.display = select.value === "__other__" ? "inline-block" : "none";
    });

    form.addEventListener("submit", async e => {
        e.preventDefault();
        try {
            const data = Object.fromEntries(new FormData(form));
            data.amount = Number(data.amount);
            data.kind = kind;
            data.category = readCategory(form);

            const res = await api("/api/transactions", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify(data),
            });

            setLastCategory(kind, data.category);
            form.reset();
            setCategoryValue(select, other, data.category);

            const flash = res.warnings && res.warnings.length ? res.warnings[0] : null;
            refresh(flash);
        } catch (err) {
            $("error").textContent = "Ошибка: " + err.message;
        }
    });
}

setupForm($("income-form"), "income");
setupForm($("expense-form"), "expense");

// ===== лимиты =====

$("limit-form").addEventListener("submit", async e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.target));
    data.amount = Number(data.amount);
    data.period = $("period").value;
    try {
        await api("/api/limits", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(data),
        });
        e.target.reset();
        refresh();
    } catch (err) {
        $("error").textContent = "Ошибка: " + err.message;
    }
});

window.editLimit = function (category) {
    const cur = limitCache[category];
    const v = prompt(`Новый лимит для «${category}»:`, cur.limit.toFixed(2));
    if (v === null) return;
    const amount = Number(v);
    if (!amount || amount <= 0) { alert("Нужно положительное число"); return; }
    api("/api/limits", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({category, period: $("period").value, amount}),
    }).then(() => refresh())
      .catch(err => $("error").textContent = "Ошибка: " + err.message);
};

window.delLimit = function (category) {
    api("/api/limits/delete", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({category, period: $("period").value}),
    }).then(() => refresh())
      .catch(err => $("error").textContent = "Ошибка: " + err.message);
};

$("delete-limits-btn").addEventListener("click", async () => {
    if (!confirm("Удалить ВСЕ лимиты?\n\nОперации останутся на месте.")) return;
    try {
        await api("/api/limits/delete_all", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({}),
        });
        refresh();
    } catch (err) {
        $("error").textContent = "Ошибка: " + err.message;
    }
});

// ===== операции: edit / delete =====

window.openEdit = function (id) {
    const t = txCache[id];
    if (!t) return;
    const f = $("edit-form");
    f.elements["id"].value = t.id;
    f.elements["kind"].value = t.kind;
    f.elements["amount"].value = t.amount;
    f.elements["category"].value = t.category;
    f.elements["date"].value = t.date;
    f.elements["description"].value = t.description || "";
    $("edit-dialog").showModal();
};

$("edit-cancel").addEventListener("click", () => $("edit-dialog").close());

$("edit-form").addEventListener("submit", async e => {
    e.preventDefault();
    const f = e.target;
    const body = {
        id: Number(f.elements["id"].value),
        kind: f.elements["kind"].value,
        amount: Number(f.elements["amount"].value),
        category: f.elements["category"].value.trim(),
        date: f.elements["date"].value,
        description: f.elements["description"].value,
    };
    try {
        await api("/api/transactions/update", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body),
        });
        $("edit-dialog").close();
        refresh();
    } catch (err) {
        alert("Ошибка: " + err.message);
    }
});

window.delTx = function (id) {
    api("/api/transactions/delete", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id}),
    }).then(() => refresh())
      .catch(err => $("error").textContent = "Ошибка: " + err.message);
};

$("delete-all-btn").addEventListener("click", async () => {
    if (!confirm("Удалить ВСЕ операции?\n\nЭто действие нельзя отменить. Лимиты сохранятся.")) return;

    try {
        await api("/api/transactions/delete_all", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({}),
        });
        refresh();
    } catch (err) {
        $("error").textContent = "Ошибка: " + err.message;
    }
});

// ===== импорт =====

$("upload-btn").addEventListener("click", () => {
    const file = $("statement-file").files[0];
    if (!file) return;
    const status = $("upload-status");
    status.textContent = "Читаю файл…";

    const reader = new FileReader();
    reader.onload = async () => {
        const b64 = reader.result.split(",")[1];
        status.textContent = "Загружаю…";
        try {
            const res = await api("/api/import", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({filename: file.name, content: b64}),
            });
            let msg = `Импортировано операций: ${res.count}`;
            if (res.errors && res.errors.length) {
                msg += `\nПропущено/ошибок: ${res.errors.length}\n`;
                msg += res.errors.slice(0, 10).join("\n");
            }
            status.textContent = msg;
            refresh();
        } catch (err) {
            status.textContent = "Ошибка: " + err.message;
        }
    };
    reader.readAsDataURL(file);
});

// ===== статистика =====

function updateStats() {
    const mode = $("stats-mode").value;
    const type = $("stats-type").value;
    const kind = $("stats-kind").value;
    const count = $("stats-count").value;
    const period = $("period").value;

    if (mode === "days") {
        $("stats-type").value = "line";
        $("stats-type").disabled = true;
        $("months-wrap").style.display = "none";
    } else {
        $("stats-type").disabled = false;
        $("months-wrap").style.display = mode === "months" ? "" : "none";
    }

    const finalType = $("stats-type").value;
    const url = `/api/chart?type=${finalType}&mode=${mode}&kind=${kind}`
              + `&period=${period}&count=${count}&t=${Date.now()}`;
    $("stats-chart").src = url;
}

["stats-mode", "stats-type", "stats-kind", "stats-count"].forEach(id =>
    $(id).addEventListener("change", updateStats));

$("period").addEventListener("change", () => { refresh(); });

// ===== старт =====
refresh();