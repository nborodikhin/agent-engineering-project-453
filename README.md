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

Сейчас сервис поддерживает проверку готовности. Запуск расследования по входному JSON будет добавлен вместе с обработкой событий.

---

<details>
<summary>Автоматические тесты Хекслета</summary>

Тесты запускаются на каждый коммит. За запуск отвечает файл `.github/workflows/hexlet-check.yml` — не удаляйте и не переименовывайте ни его, ни репозиторий.

</details>

## О Хекслете

[Хекслет](https://ru.hexlet.io/) — школа программирования: авторские программы обучения с практикой, поддержкой наставников и реальными проектами, которые остаются в резюме. Этот репозиторий — один из таких проектов.
