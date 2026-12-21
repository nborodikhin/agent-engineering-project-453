# Агент разбора инцидентов

[![hexlet-check](https://github.com/nborodikhin/agent-engineering-project-453/actions/workflows/hexlet-check.yml/badge.svg)](https://github.com/nborodikhin/agent-engineering-project-453/actions)

Соберите workflow с агентом на OpenAI Agents SDK. Получайте ошибки приложения, расследуйте причины и открывайте проверенные PR. Выбирайте Python или TypeScript.

Учебный проект Хекслета: https://ru.hexlet.io/programs/agent-engineering


## Стек

- Разное

## Установка

Для локального запуска нужны Python 3.12 или новее, `uv` и `make`.

```bash
git clone https://github.com/nborodikhin/agent-engineering-project-453.git
cd agent-engineering-project-453
make setup
```

## Использование

Запустите HTTP-сервис из корня репозитория.

```bash
make start
```

По умолчанию сервис слушает `0.0.0.0:8080`. Проверьте готовность в другом терминале.

```bash
curl --fail http://127.0.0.1:8080/health
```

Чтобы изменить адрес или порт, задайте `HOST` и `PORT` при запуске.

```bash
HOST=127.0.0.1 PORT=8081 make start
```

### Запуск расследования из CLI

Скопируйте `examples/run-input.json` в `run-input.json` в корне проекта. Укажите событие из своего приложения, путь к локальной Git-копии в `repository.url`, SHA из `event.release` в `repository.ref` и параметры модели. Для расследования задайте `phase=investigate`.

```bash
uv run --no-sync python -m incident_agent run run-input.json
```

Агент читает событие и исходники через OpenAI Agents SDK. CLI возвращает журнал вызовов, полученные свидетельства и отчёт, если его ссылки прошли проверку. Файлы `run-input.json` и `incident-state.json` исключены из Git.

Чтобы создать issue, задайте `github.repository` в формате `OWNER/REPO` и передайте `GITHUB_TOKEN` с правом записи в Issues через окружение. Повторный запуск использует issue с тем же ключом инцидента. Для проверки без записи задайте `dryRun: true`. Для подставного GitHub укажите его адрес в `github.apiBase`, и токен не будет передан этому серверу.

### Полный workflow и повторная проверка CI

Для исправления задайте в `run-input.json` настоящие `event`, `repository`, `model`, `github.repository`, `phase: "repair"` и `statePath`. Для GitHub можно использовать `GITHUB_TOKEN` или существующую авторизацию `gh auth login`. Для совместимого API переменные `MODEL_BASE_URL` и `MODEL_API_KEY` задают адрес и ключ; адрес должен совпадать с `model.baseUrl`. Не записывайте ключи в JSON. Команды приложения требуют Node 26 и pnpm из `packageManager`; зависимости доступны в Docker-образе проекта.

```bash
uv run --no-sync python -m incident_agent run run-input.json
```

Для повторного получения CI измените в том же входном файле только `phase` на `ci`, сохранив `statePath`, событие и репозитории, затем повторите команду. Модель при этом не вызывается. `CI_PENDING` означает, что проверки ещё выполняются или недоступны; ссылки сохраняются в файле состояния. `CI_FAILED` сохраняет ссылку на неуспешную проверку.

Чтобы запустить стенд и получить события, в отдельной копии incident-lab выполните:

```bash
make up
make traffic
make events
```

Подставной GitHub для локальной проверки можно запустить командой `npx @hexlet/agent-engineering-incident-agent-server start --repo ../incident-lab` и передать его адрес в `github.apiBase`. Собственные проверки проекта запускаются командами `make test` и `make lint`.

Поля `config.maxTurns`, `config.maxModelCalls`, `config.maxToolCalls`, `config.timeoutMs` и `config.outputBytes` задают общие лимиты исправления. `config.maxRepairAttempts` ограничивает число циклов до пяти (по умолчанию три). При заданном `statePath` агент сохраняет статус, отчёт, журнал и ссылки в JSON. При `dryRun: true` workflow сохраняет локальный отчёт без записи в GitHub; уже сохранённые внешние ссылки остаются в файле состояния.

Для тестов задайте `model.provider=scripted` и массив `model.replies`. Ответ с `calls` запускает настоящие инструменты через SDK Runner, а ответ с `report` проходит обычную проверку отчёта. Результат такого прогона содержит `mode=mock`. Вызовы LM Studio или OpenAI дают `mode=live`.

### Изолированная рабочая копия и проверка регрессии

Этап `phase=repair` создаёт отдельную Git-копию приложения в `var/workspaces/`; исходный репозиторий и работающий стенд не изменяются. Агент получает только ограниченные инструменты чтения, записи файлов в `src`, `public` и новых файлов в `tests/`, а также фиксированные команды `make test`, `make lint` и `verify_app`. Он не получает командную оболочку. Запись в `.git`, CI, `src/telemetry.ts`, секреты и существующие тесты запрещена. После неудачной проверки workflow возвращает агенту её журнал и разрешает ограниченное число повторных попыток.

Команды приложения запускаются в рабочей копии с минимальным окружением без ключа модели и GitHub token. Временные файлы процессов направляются в `.process-tmp` внутри рабочей копии и удаляются после завершения команды. Для каждого процесса установлен тайм-аут; при его истечении завершается вся группа дочерних процессов. При внешнем SIGTERM завершение дочерних процессов пока не гарантируется. Перед работой workflow проверяет зависимости, тесты и линтер исходной версии. После создания регрессионного теста он временно возвращает `src/` и `public/` к исходному SHA, запускает Vitest и читает его JSON-отчёт из файла, затем восстанавливает кандидата. Падение засчитывается только при выполнении теста с assertion failure без ошибок импорта и запуска. Для кандидата повторяются проверка регрессии, все тесты и линтер. Независимый инструмент запускает приложение с чистой базой и проверяет три целевых запроса и три контрольных сценария из `docs/contracts.md`. Если проверка не проходит, её журнал передаётся агенту через SDK-инструменты; произвольные shell-команды из ответа не исполняются.

Граница защиты этого режима — отдельная рабочая копия и разрешённые операции инструментов с контролем процессов. Это не системная песочница: сам агентный процесс работает с правами пользователя и должен запускаться в доверенной среде. Dockerfile заранее заполняет хранилище пакетов и метаданных для `main` и ревизии проверочного набора. При сборке для другой версии приложения задайте `INCIDENT_LAB_REPOSITORY` и `INCIDENT_LAB_REF`; проверочный источник настраивается отдельно через `INCIDENT_LAB_FIXTURE_REPOSITORY` и `INCIDENT_LAB_FIXTURE_REF`. Пустой `INCIDENT_LAB_FIXTURE_REF` отключает его загрузку. Во время запуска пути можно переопределить через `APP_PNPM_STORE` и `APP_PNPM_CACHE`; без настройки используются каталоги `var/pnpm-store` и `var/pnpm-cache`.

### Группировка событий из JSONL

```bash
uv run --no-sync python -m incident_agent ingest examples/events.jsonl
```

Команда группирует события по ключу инцидента и указывает номера строк с ошибками. Чтобы выбрать события конкретного запуска или релиза, используйте `--run-id` и `--release`.

### Проверка вызова инструмента в LM Studio

Запустите сервер LM Studio и загрузите модель `google/gemma-4-e2b`. Если на сервере включена аутентификация, задайте токен LM Studio в переменной окружения `MODEL_API_KEY`. Запрос использует синтетические данные.

Чтобы отключить режим рассуждений у совместимой модели, задайте `model.reasoningEffort` со значением `none`.

```bash
export LM_STUDIO_BASE_URL=http://127.0.0.1:1234/v1
export LM_STUDIO_MODEL=google/gemma-4-e2b

python3 - <<'PY'
import json
import os
from urllib.request import ProxyHandler, Request, build_opener

payload = {
    "model": os.environ["LM_STUDIO_MODEL"],
    "messages": [
        {"role": "user", "content": "Call read_event now. This is a synthetic tool test."}
    ],
    "tools": [{
        "type": "function",
        "function": {
            "name": "read_event",
            "description": "Read a synthetic test event",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }],
    "tool_choice": "auto",
    "temperature": 0,
    "max_tokens": 512,
}
headers = {"Content-Type": "application/json"}
if token := os.environ.get("MODEL_API_KEY"):
    headers["Authorization"] = f"Bearer {token}"

base_url = os.environ["LM_STUDIO_BASE_URL"].rstrip("/")
request = Request(f"{base_url}/chat/completions", json.dumps(payload).encode(), headers)
with build_opener(ProxyHandler({})).open(request, timeout=60) as response:
    message = json.load(response)["choices"][0]["message"]

names = [call["function"]["name"] for call in message.get("tool_calls") or []]
if names != ["read_event"]:
    raise SystemExit(f"Expected read_event, got {names}")
print("OK: read_event")
PY
```

---

<details>
<summary>Автоматические тесты Хекслета</summary>

Тесты запускаются на каждый коммит. За запуск отвечает файл `.github/workflows/hexlet-check.yml` — не удаляйте и не переименовывайте ни его, ни репозиторий.

</details>

## О Хекслете

[Хекслет](https://ru.hexlet.io/) — школа программирования: авторские программы обучения с практикой, поддержкой наставников и реальными проектами, которые остаются в резюме. Этот репозиторий — один из таких проектов.
