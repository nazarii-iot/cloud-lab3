# Реляційна база даних та історія вимірювань

Результати обробки зберігаються в кластері Aurora PostgreSQL `lab3-iot-postgres` у регіоні `eu-north-1`. Під час виклику `processor` з дією `init_schema` модуль [db.py](../functions/db.py) створює схему в базі `postgres`.

## Структура таблиці

Для всіх типів використано одну таблицю measurements. Нижче наведено її поля та первинний ключ.

```sql
CREATE TABLE measurements (
    sensor_id varchar(64) NOT NULL,
    measured_at timestamptz NOT NULL,
    sensor_type varchar(16) NOT NULL,
    value double precision NOT NULL,
    unit varchar(32) NOT NULL,
    lat double precision NOT NULL,
    lon double precision NOT NULL,
    anomaly boolean NOT NULL,
    object_key text,
    processed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (sensor_id, measured_at)
);
```

У реалізації також є обмеження CHECK для допустимих типів датчиків, діапазонів координат і наявності object_key лише у камери. Під час ініціалізації використовується CREATE TABLE IF NOT EXISTS, тому повторний виклик не створює другу таблицю.

Усі датчики мають спільні поля, тому для них використано одну таблицю. Поле `sensor_type` визначає тип датчика. Один запит повертає історію для будь-якого типу.

PRIMARY KEY створює складений B-tree індекс за sensor_id і measured_at. Спочатку запит відбирає конкретний датчик, потім потрібний часовий діапазон. Зворотне читання цього індексу підходить для сортування від найновішого запису до найстарішого.

Поле `measured_at` містить час вимірювання, а `processed_at` фіксує час обробки. Різниця залежить від очікування у черзі та повторних спроб. API об’єднує координати `lat` і `lon` в об’єкт `location`.

## Запит історії

Маршрут GET /sensors/{sensor_id}/history обслуговує Lambda history. За замовчуванням використовується source=sql. Параметри from і to задають включні межі часу у форматі ISO 8601 з часовим поясом. Обидва параметри необов'язкові. limit приймає значення від 1 до 100. Якщо його не передано, повертається до 20 записів.

API повертає масив JSON від найновішого вимірювання до найстарішого. Якщо записів немає, відповідь містить `[]`. Для SQL повертаються оброблені значення, одиниці вимірювання, ознака аномалії та час обробки. Для камери додаються ключ об’єкта й тимчасова адреса читання.

Запит у PowerShell вибирає до п’яти показів тестового датчика за дві секунди.

```powershell
$url = terraform -chdir=terraform output -raw api_url
$key = terraform -chdir=terraform output -raw api_key
curl.exe -sS -G "$url/sensors/demo-temperature-4f44de31d9/history" -H "x-api-key: $key" --data-urlencode "source=sql" --data-urlencode "from=2026-11-27T16:08:49Z" --data-urlencode "to=2026-11-27T16:08:51Z" --data-urlencode "limit=5"
```

Під час тесту `python scripts/demo.py` 27 листопада 2026 року API повернув два записи.

```json
[
  {
    "sensor_id": "demo-temperature-4f44de31d9",
    "sensor_type": "temperature",
    "value": 100.0,
    "unit": "C",
    "anomaly": true,
    "measured_at": "2026-11-27T16:08:50.613032Z",
    "processed_at": "2026-11-27T16:09:16.697923Z",
    "location": {
      "lat": 49.8397,
      "lon": 24.0297
    }
  },
  {
    "sensor_id": "demo-temperature-4f44de31d9",
    "sensor_type": "temperature",
    "value": 20.0,
    "unit": "C",
    "anomaly": false,
    "measured_at": "2026-11-27T16:08:49.613007Z",
    "processed_at": "2026-11-27T16:09:16.698891Z",
    "location": {
      "lat": 49.8397,
      "lon": 24.0297
    }
  }
]
```

Новіше вимірювання 212 °F відповідає 100 °C і перевищує межу 85 °C, тому має ознаку `anomaly=true`. Попередній показ 68 °F відповідає 20 °C.

SQL-запит історії використовує параметри pg8000 для sensor_id, меж часу і limit. Ці значення не додаються до SQL через конкатенацію рядків. Складений ключ і INSERT з ON CONFLICT DO NOTHING захищають від дублювання при повторній доставці.

## Підключення функцій до бази

У цій конфігурації Aurora створюється через CloudFormation із WithExpressConfiguration, а сам stack описано в Terraform. Express створює serverless writer і керований шлюз доступу. Для прикладних запитів використовується PostgreSQL через TCP і TLS, а не Data API.

Функції processor і history за допомогою boto3 формують тимчасовий IAM-токен і передають його драйверу pg8000 під час нового підключення. TLS перевіряє сертифікат та ім'я хоста. Ролі цих двох функцій мають rds-db:connect до конкретного ресурсу бази й користувача postgres. Постійний пароль бази в коді не зберігається.

З'єднання закривається після запиту, зокрема після помилки. Для запитів задано тайм-аути й обмежені повтори тимчасових збоїв. Закриття непотрібних підключень також важливе для переходу Aurora в автопаузу. У конфігурації задано від 0 до 2 ACU та 300 секунд простою перед паузою.

Кожен паралельний виклик Lambda може відкрити власне підключення до PostgreSQL. Кількість з’єднань обмежує параметр `max_connections`. Для зменшення навантаження `processor` записує пакет одним запитом INSERT. Для обробки черги налаштовано до чотирьох одночасних викликів.

Обидві функції підключаються до бази під користувачем `postgres`.

## Перевірка запису та читання

Під час тесту `scripts/demo.py` функція `history` повернула обидва вимірювання за вказаний інтервал. Повторне надсилання того самого показу не створило додаткового рядка.
