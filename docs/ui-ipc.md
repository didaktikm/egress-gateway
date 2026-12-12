# Протокол между веб-интерфейсом и супервизором

Веб-интерфейс (`egress_ui`) не хранит состояние шлюза. Он читает его у супервизора и отправляет ему действия через Unix-сокет `paths.socket` из `supervisor.yaml`; в `ui.env` тот же путь лежит в `EGRESS_CORE_SOCKET`.

| Переменная UI | Значение |
|---|---|
| `EGRESS_CORE_SOCKET` | путь к сокету; если задан, UI работает через супервизор |
| `EGRESS_UI_BACKEND` | `demo` — принудительно демо-данные в памяти; `socket` — только сокет |
| `EGRESS_CORE_TIMEOUT` | таймаут одного вызова, с (по умолчанию 5) |

Если сокет задан, а супервизор не отвечает, UI показывает страницу «Супервизор недоступен» (HTTP 503) и ничего не меняет. `/healthz` при этом отвечает 200: он проверяет сам UI.

Решение: файлы шлюза (`direct-domains.conf`, `supervisor.yaml`, состояние fail-open) пишет и сервисы (dnsmasq, клиент VPN) перезапускает только супервизор. UI работает без привилегий и меняет шлюз только через методы ниже.

## Кадры

Одна строка JSON на запрос и на ответ, UTF-8, не больше 16 МиБ. Реализация: `app/egress_core/ipc.py`.

```json
{"id": 1, "method": "location.connect", "params": {"location": "Paris", "reason": "жалоба"}, "actor": "ivanov"}
{"id": 1, "result": {"message": "Туннель переключён: Helsinki → Paris."}}
{"id": 1, "error": {"code": "rejected", "message": "Paris в чёрном списке до 16:10."}}
```

`actor` — пользователь из заголовка SSO-прокси; супервизор пишет его в аудит. Коды ошибок: `rejected` (текст показывается администратору как есть), `bad_request`, `internal`.

## Методы (версия протокола 1)

| Метод | Параметры | Результат |
|---|---|---|
| `state.get` | — | снимок состояния, поле `protocol: 1` |
| `speed.series` | `range`: `24h` \| `7d` \| `30d` | `[[ISO-время, Мбит/с], …]` |
| `tunnel.restart` | — | `{message}` |
| `location.connect` | `location`, `reason` | `{message}` |
| `location.pin` | `location`, `hours`, `reason` | `{message}` |
| `location.unpin` | — | `{message}` |
| `location.unblacklist` | `location` | `{message}` |
| `locations.refresh` | — | `{message}` |
| `domains.preview` | `domain` | `{message}` |
| `domains.add` | `domain`, `comment` | `{message}` |
| `domains.toggle` / `domains.delete` | `id` | `{message}` |
| `report.direct` | `id`, `domain`, `reply` | `{message}` |
| `report.tunnel` / `report.close` | `id`, `reply` | `{message}` |
| `settings.save` | `values` (поля формы как строки) | `{message}` |
| `settings.rollback` | `version` | `{message}` |

Формат снимка и эталонная реализация всех методов — `app/egress_ui/remote.py` (`to_wire`, `store_handler`). Супервизор должен отвечать так же; тесты `app/tests/test_ipc.py` проверяют UI против этой эталонной реализации через настоящий сокет.

## Локальная проверка

```bash
cd app && . .venv/bin/activate
python -m egress_ui.mock_supervisor --socket /tmp/egress.sock &
EGRESS_CORE_SOCKET=/tmp/egress.sock uvicorn egress_ui.app:app --reload
```

## Сторона супервизора

`python -m egress_core --config supervisor.yaml` поднимает сокет (режим 0660, группа сервиса) и отвечает на методы выше (`egress_core/service.py`):

- Состояние, которое ведут администраторы (домены, отчёты, версии настроек, пин, чёрный список, текущая локация), хранится одним JSON-документом в `state_dir/egress.db` (SQLite). Аудит, события и пробы лежат в отдельных таблицах.
- Каждое действие выполняется как транзакция. Если команда упала, состояние в памяти и файлы возвращаются к прежним, а в базу ничего не пишется.
- Прямые домены: `direct-domains.conf` пишется атомарно, затем `dnsmasq --test` и `systemctl restart dnsmasq`. При ошибке возвращается прежний файл.
- Fail-open: значение из настроек пишется в `fail_open_file`.
- Ручное подключение и перезапуск клиента вызывают `adguardvpn-cli` из секции `commands`. Если подключение не удалось, локация попадает в чёрный список на `blacklist_h` часов, это записывается в аудит, а туннель остаётся прежним.
- При первом запуске настройки берутся из `supervisor.yaml`, а домены импортируются из уже существующего `direct-domains.conf`.

Ещё не сделано (этап 2): пробы и liveness-проверки, автоматическое переключение через `Controller`, разбор `adguardvpn-cli list-locations`, статистика маршрутизации. До этого график скорости и показатели проб пустые. Флаги `adguardvpn-cli` нужно сверить на тестовой ВМ.
