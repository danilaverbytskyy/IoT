# Эффективные методы индексирования и агрегации временных рядов в контексте IoT

docker compose exec -u 0 superset bash -lc "chown -R superset:superset /app/superset_home"
docker compose exec -u 0 superset bash -lc "python -m pip install --no-cache-dir --upgrade --target=/app/.venv/lib/python3.10/site-packages psycopg2-binary"

## Подготовка окружения

Для демонстрации нужны Python 3.12 и Docker Compose. Из корня репозитория установите зависимости в виртуальное окружение:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Импорт измерений

Из корня репозитория запустите TimescaleDB и примените схему:

```bash
docker compose up -d --wait timescaledb
docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db < db/create_tables_indexes.sql
```

Схема создаёт hypertable `sensors_data` с секционированием по `datetime` и интервалом 7 дней. Первичный ключ — `(id, datetime)`. TimescaleDB добавляет штатный B-tree по `datetime DESC`. Время хранится в `TIMESTAMP`, поскольку исходный файл не содержит часового пояса.

Если таблица создана прежней версией схемы, команда переносит существующие строки в чанки. Для миграции у всех строк должна быть дата измерения.

Затем запустите импорт:

```bash
python scripts/extract_data.py /путь/к/data.txt
```

Без аргумента скрипт ищет `data/data.txt` в корне репозитория. Измерения хранятся вне Git, папка `data/` уже добавлена в `.gitignore`. Параметры подключения можно переопределить переменными `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` и `PGPASSWORD`.

Скрипт выводит число строк файла, отклонённых строк, повторов внутри файла, уже сохранённых измерений и новых записей. Измерение определяется парой `(datetime, mote_id)`. При повторе внутри файла выбирается первое корректное измерение, а ранее загруженные измерения сохраняют свои значения.

## Запросы к измерениям

Запускайте команды из корня репозитория после импорта. Все запросы включают начало периода и исключают его конец. Для выборки одного датчика укажите `mote_id`.

```bash
# Один датчик за час
docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  -v mote_id=48 -v 'start_at=2004-03-01 10:00:00' -v 'end_at=2004-03-01 11:00:00' \
  < db/queries/sensor_readings.sql

# Все датчики за неделю. Вывод сохраняется в CSV.
docker compose exec -T timescaledb psql -X --csv -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  -v 'start_at=2004-03-01 00:00:00' -v 'end_at=2004-03-08 00:00:00' \
  < db/queries/all_sensor_readings.sql > /tmp/iot-readings.csv

# Почасовая агрегация температуры по датчикам за сутки
docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  -v 'start_at=2004-03-01 00:00:00' -v 'end_at=2004-03-02 00:00:00' \
  < db/queries/hourly_temperature.sql
```

Для агрегации за полные часы задавайте границы периода в начале часа. `measurement_count` учитывает измерения с заполненной температурой, как и расчёты среднего, минимума и максимума.

## Сравнение индексов

```bash
python scripts/benchmark_indexes.py --output-dir /tmp/iot-index-benchmark
```

Скрипт использует оба запроса выборки из предыдущего раздела. Он сравнивает текущую схему, добавление B-tree по `(mote_id, datetime)` и добавление BRIN по `datetime`. Для каждой конфигурации выполняется один прогревочный и десять измеряемых запусков каждого запроса. Для других дат, датчика или числа прогонов доступны параметры в `--help`. Настройки подключения берутся из тех же переменных PostgreSQL, что и при импорте.

Запускайте эксперимент в базе разработки. На время замеров скрипт блокирует запись в `sensors_data` и откатывает создание дополнительных индексов. Укажите новый каталог для каждого запуска. В `summary.csv` сохраняются времена выполнения в миллисекундах, статистика буферов и размер дополнительного индекса с учётом всех чанков. В `plans.json` сохраняются полные JSON-планы измеряемых прогонов, а в `metadata.json` — параметры запросов, версии, настройки и состав базовых индексов.

## Почасовой Continuous Aggregate

Создайте представление после применения схемы. Обновляйте его после импорта, задавая границы полных часов, в которые попали новые или изменённые измерения. Пример для недели:

```bash
docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  < db/create_hourly_temperature.sql

docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  -v 'start_at=2004-03-01 00:00:00' -v 'end_at=2004-03-08 00:00:00' \
  < db/refresh_hourly_temperature.sql

docker compose exec -T timescaledb psql -X -v ON_ERROR_STOP=1 -U postgres -d iot_db \
  -v 'start_at=2004-03-01 00:00:00' -v 'end_at=2004-03-08 00:00:00' \
  < db/queries/hourly_temperature_materialized.sql
```

Для сравнения с обычным SQL-запросом используйте те же границы полных часов. Представление возвращает результаты последнего обновления.

```bash
python scripts/benchmark_aggregates.py --output-dir /tmp/iot-aggregate-benchmark
```

Скрипт копирует измерения за выбранный период во временную БД, поэтому для эксперимента нужны права на создание БД и расширения TimescaleDB. После первого обновления он проверяет совпадение обеих выборок и выполняет один прогревочный и десять измеряемых запусков каждого запроса. Затем загружает реальные измерения за следующий час и отдельно измеряет время обновления этого часа. Для `AVG` используются абсолютный и относительный допуски `1e-9`. Остальные результаты сравниваются точно.

В `summary.csv` сохраняется серверное время выполнения запросов, в `refresh.csv` — время вызовов обновления вместе с ожиданием ответа клиента. Оба файла используют миллисекунды. Параметры и планы сохраняются в `metadata.json` и `plans.json`. Для другого периода используйте `--start-at` и `--end-at`. В исходной БД должны быть данные за выбранный период и следующий час.

## Демонстрация MVP

На чистой базе примените схему и импортируйте `data/data.txt` по инструкциям выше. Создайте и обновите Continuous Aggregate за неделю из примера. Затем запустите оба эксперимента и построение графиков:

```bash
result_dir=$(mktemp -d)
python scripts/benchmark_indexes.py --output-dir "$result_dir/indexes"
python scripts/benchmark_aggregates.py --output-dir "$result_dir/aggregates"
python scripts/plot_results.py \
  --index-results "$result_dir/indexes" \
  --aggregate-results "$result_dir/aggregates" \
  --output-dir "$result_dir/figures"
printf 'Результаты: %s\n' "$result_dir"
```

Для приложенного датасета полный импорт должен загрузить 1 819 432 измерения. По умолчанию график температуры показывает датчик № 48 за ту же неделю. В каталоге `figures` будут CSV с почасовыми температурами и три PNG с температурой, сравнением индексов и сравнением агрегации.

После запуска TimescaleDB выполните `python -m pytest -q`. Интеграционные тесты создают отдельные БД с небольшими наборами. Им нужны те же права, что и скрипту сравнения агрегаций. Исходный файл измерений для тестов не требуется.
