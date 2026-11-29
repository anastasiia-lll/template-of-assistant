# Реєстр робіт: пункти `W`

## Що таке W

`W<N>` (W1, W2, W12…) — один пункт роботи. Дедлайн, пріоритет на сьогодні, «чекаємо на когось» і картка на дошці — це не чотири різні речі, а поля одного пункту: `due`, `today`, `who`, `on_board`. Інших обʼєктів немає.

Реєстр — джерело правди. Дашборд (`00-dashboard.md`), дошка й handoff — лише його рендери: руками їх не правлять, правлять реєстр.

Файли лежать поруч із `registry.py`:

- `items.jsonl` — пункти, один на рядок (видно в diff, що саме змінилося);
- `events.jsonl` — журнал подій (лист, повідомлення, зустріч). Тільки дописується, нічого не правиться;
- `archive/YYYY-MM.jsonl` — закриті пункти після `archive`;
- `daily.jsonl` — денні лічильники (`snapshot`).

Каталог можна перевизначити змінною `REGISTRY_DIR`. Імʼя менеджера, часовий пояс і дошка беруться з `config/instance.json` (шлях — змінна `INSTANCE_CONFIG`). Лише стандартна бібліотека Python, запис під блокуванням і атомарний.

## Команди

```
python3 registry/registry.py add --title "Підготувати бриф до зустрічі з партнером" --due 2026-10-20 --origin new-ask
python3 registry/registry.py list [--status open] [--all]
python3 registry/registry.py today                  # постійні, порядок дня, окремо — що чекає
python3 registry/registry.py due [2026-10-20]       # строк сьогодні або раніше
python3 registry/registry.py waiting                # чекаємо на інших
python3 registry/registry.py show W12
python3 registry/registry.py set W12 --status waiting --who "асистент"
python3 registry/registry.py set W12 --due 2026-10-25 --why capacity [--inferred]
python3 registry/registry.py set W12 --standing 0.0 | --no-standing
python3 registry/registry.py rank W12=1 W7=2 W3=3   # порядок дня цілком; решта знімається
python3 registry/registry.py note W12 "що зроблено"
python3 registry/registry.py doc W12 --where docs/brief.md --review   # у чергу на вичитку
python3 registry/registry.py review                 # черга вичитки й погодження
python3 registry/registry.py close W12 --note "..." # лише зі слів менеджера
python3 registry/registry.py dashboard              # блок «Сьогодні» для 00-dashboard.md
python3 registry/registry.py event --channel slack --what "..." [--w W12]
python3 registry/registry.py events [--w W12] [--since 2026-10-01]
python3 registry/registry.py stats | snapshot | backfill
python3 registry/registry.py render                 # дошка GitHub Projects (якщо ввімкнена)
python3 registry/registry.py archive                # закриті → archive/
```

`origin` (звідки пункт): `new-ask`, `reply-chain`, `detected`, `backlog`, `self`, `base-build`, `unknown`. `--inferred` означає «агент вивів із контексту»; таке значення завжди друкується з позначкою `(inferred)`, і слово менеджера (та сама команда без `--inferred`) його замінює.

## Правила

1. **`done` — тільки зі слів менеджера.** Ні агент, ні асистент не закривають пункт з власного висновку. `set --status done` заборонено; закриття — лише `close`.
2. **Порядок дня — рішення менеджера.** `rank` лише записує його, `dashboard` лише друкує, нічого не пересортовуючи. `rank` переписує порядок цілком; хто не названий — випадає. Місця 1–10 — ешелон 1, 11+ — ешелон 2 («якщо буде час»).
3. **`waiting` не входить у порядок дня.** Якщо мʼяч у іншої людини, пункт іде в окрему секцію «Чекаємо на інших». `set --status waiting` сам знімає місце в порядку дня, а `rank` відмовляє ранжувати такий пункт.
4. **Постійні пункти** (`--standing 0.0`, `0.1`…) — щоденні, стоять над порядком дня, у ліміт десяти не входять. `rank` їх не ранжує й не знімає; `waiting` їм не ставиться; `close` відмовляє без `--force-standing` (і цей прапорець — лише з прямих слів менеджера). Денний результат — через `note`.
5. **Перенос строку — лише з `--why`.** Причина: `external | capacity | correction | merge | unknown`. Без неї зміна наявного строку відхиляється. Історія переносів (`due_history`) тільки дописується. Перший строк — не перенос.
6. **Подія — не пункт.** Лист чи повідомлення пишеться в `events.jsonl`; пункт з нього народжується лише через розбір, і подія лишається його джерелом.
7. **Дошка вимкнена за замовчуванням.** Поки в `config/instance.json` стоїть `"board": {"enabled": false}`, `render` друкує «дошку вимкнено в config/instance.json» і нічого не робить, а `archive` дошки не торкається.

## Тести

```
python3 -m unittest discover -s tests -v
```

Тести працюють лише з тимчасовими каталогами й вигаданою вибіркою `tests/fixtures/items.sample.jsonl`.
