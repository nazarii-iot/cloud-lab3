# Лабораторна робота №3 — IoT та serverless (AWS)

Обробка телеметрії трьох числових датчиків і камери. Емулятор → API Gateway HTTP API → Lambda ingest → SQS → Lambda processor → Aurora PostgreSQL Serverless v2 Express + DynamoDB. Історія читається через окрему Lambda. Зображення завантажуються напряму в приватний S3, SQS має DLQ. Регіон: **Stockholm (`eu-north-1`)**. Усі хмарні ресурси цієї роботи описані в Terraform (Aurora Express — через керований ним CloudFormation stack); ресурси попередніх лабораторних не потрібні, крім AWS-акаунта, IAM-доступу й бюджету.

## Публічна адреса приймача

<!-- API_URL_START -->
`https://u6qdb29adj.execute-api.eu-north-1.amazonaws.com/measurements`
<!-- API_URL_END -->

## Оновлення після FreeTierRestrictionError

Ця версія працює за схемою Aurora Express, яку AWS вимагає на Free Plan. Не переходити на Paid Plan для цього виправлення. Попередній кластер не створився, але решта ресурсів могла створитися успішно.

- Розпакувати ZIP **поверх існуючого каталогу** `C:\study\lab3`: у ZIP верхній каталог `lab3`, тому розпаковувати в `C:\study`, погодившись на заміну файлів. Не видаляти старий каталог, `terraform/terraform.tfstate`, `terraform/terraform.tfstate.backup`, `.terraform.lock.hcl` та `.terraform/`. State містить секрети; не передавати й не комітити його.
- Зберегти той самий `project_name`, AWS-профіль та регіон. Якщо є локальний `terraform.tfvars`, видалити з нього стару змінну `db_engine_version`, вона більше не використовується.
- Запустити `deploy.ps1` як нижче. План може видалити старі VPC, дві підмережі, security group та DB subnet group, які Express не використовує. SQS, DynamoDB, S3, API key та інші вже створені ресурси зберігаються, якщо вони є в state. Переглянути план перед `yes`. Якщо state містить старий успішно створений кластер RDS, скрипт зупиниться, щоб не видаляти його без окремої міграції.
- Якщо сесія прострочена: `aws login --profile lab1-admin`. Після цього повторити `deploy.ps1`.

## Запуск (Windows PowerShell)

Потрібні [Python 3.13](https://www.python.org/downloads/), [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), [Terraform 1.6+](https://developer.hashicorp.com/terraform/install) у PATH. Docker потрібен лише для контейнерного запуску емулятора. Увімкнути MFA для root і переконатися, що бюджет з email-сповіщенням із лабораторної №1 уже є; не працювати від root. IAM-користувач `lab1-admin` має мати права на створення ресурсів Lambda, IAM, RDS, CloudFormation, API Gateway, CloudWatch, SQS, DynamoDB, S3, передачу ролей та, при оновленні попередньої версії, EC2/VPC для видалення старих мережевих ресурсів. Не використовувати ключі від іншого AWS-акаунта.

1. Розпакувати ZIP і відкрити PowerShell у каталозі `lab3`. Використати наявний профіль. Для авторизації через AWS login, якщо сесія прострочена:

   ```powershell
   aws login --profile lab1-admin
   aws sts get-caller-identity --profile lab1-admin
   ```

   Перевірити, що ARN належить потрібному IAM-користувачу. Ім'я профілю локальне: якщо ваш IAM вже налаштований як `default`, замість повторного створення ключів можна використовувати `-Profile default`. Видалити з поточного shell чужі `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN`, якщо вони перекривають профіль.

2. Розгорнути інфраструктуру. Скрипт не підтверджує платні дії автоматично; переглянути план і ввести `yes` на запит Terraform:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\deploy.ps1
   ```

   Якщо профіль `default`: `powershell -ExecutionPolicy Bypass -File .\deploy.ps1 -Profile default`. Aurora створюється довше за інші компоненти. Скрипт встановлює залежності емулятора, збирає Linux-сумісний пакет Lambda через `scripts/build.py`, виконує `terraform init`, `validate`, `apply`, створює таблицю через Lambda, отримує вихідні параметри, заповнює ігнорований Git локальний конфіг. Не переривати `apply` без необхідності. Якщо потрібен ручний запуск:

   ```powershell
   $env:AWS_PROFILE = 'lab1-admin'
   $env:AWS_DEFAULT_REGION = 'eu-north-1'
   python -m pip install -r emulator/requirements.txt
   python scripts/build.py
   terraform -chdir=terraform init
   terraform -chdir=terraform validate
   terraform -chdir=terraform apply
   python scripts/configure.py
   ```

3. Перевірити роботу API та сховищ на реальних даних. Перший запит після автопаузи Aurora може отримати 503; сценарій очікує готовність історії:

   ```powershell
   python scripts/demo.py
   python emulator/emulator.py --duration 300
   ```

   Емулятор працює 5 хвилин, кожні 5 секунд показує лічильники успіхів та помилок. Після завершення почекати, доки обробляться повідомлення, які залишились у черзі. Для 10 хвилин: `--duration 600`. Для бонусу DLQ запустити в окремому терміналі `python scripts/demo.py --dlq --profile lab1-admin` і залишити до появи повідомлення (до приблизно 9–12 хвилин з урахуванням SQS poll/retry). Можна паралельно запустити емулятор. Жодних попередньо підготовлених результатів чи скриншотів немає: цей сценарій перевіряє саме розгорнуті ресурси.

4. Перевірити логи та історію (окремий PowerShell):

   ```powershell
   $env:AWS_PROFILE = 'lab1-admin'
   $env:AWS_DEFAULT_REGION = 'eu-north-1'
   $url = terraform -chdir=terraform output -raw api_url
   $key = terraform -chdir=terraform output -raw api_key
   $log = terraform -chdir=terraform output -raw processor_log_group
   aws logs tail $log --since 10m --follow --region eu-north-1
   ```

   `Ctrl+C` зупиняє перегляд журналу. У іншому терміналі з такими ж змінними `$url` і `$key`:

   ```powershell
   curl.exe -sS -H "x-api-key: $key" "$url/sensors/temperature-01/history?limit=5"
   curl.exe -sS -H "x-api-key: $key" "$url/sensors/temperature-01/history?source=nosql&limit=5"
   $items = Invoke-RestMethod -Uri "$url/sensors/camera-01/history?limit=1" -Headers @{'x-api-key'=$key}
   if ($items.Count -gt 0) { Invoke-WebRequest -Uri $items[0].download_url -OutFile "$env:TEMP\lab3-camera.png"; Invoke-Item "$env:TEMP\lab3-camera.png" }
   ```

   Для демонстрації наповнення Aurora — підрахунок рядків через `aws lambda invoke` (див. `docs/DATA.md`), DynamoDB — таблиця `$raw = terraform -chdir=terraform output -raw raw_table` у консолі AWS. S3 та DLQ також можна переглянути у консолі, нічого не створюючи вручну. Публічний URL у README після розгортання можна комітити, API-ключ і підписані URL — ні.

5. Після захисту видалити **всі ресурси цієї лабораторної** (включно із даними у S3/DynamoDB/Aurora, без фінального snapshot):

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\destroy.ps1
   ```

   Підтвердити `yes`, перевірити успішне завершення. Для іншого профілю використати відповідний `-Profile`. Не видаляти Terraform state до завершення destroy. Існуючі IAM-користувач і бюджет лабораторної №1 залишаються без змін. README все ще міститиме старий URL після destroy; він перестане працювати.

## API

Усі ендпоінти потребують заголовка `x-api-key`. `POST /measurements` повертає `202` та `message_id` SQS; неправильне повідомлення → `400`, неправильний ключ → `401`. `GET /sensors/{sensor_id}/history?from=...&to=...&limit=20&source=sql` повертає масив від новішого до старішого; `source=nosql` повертає сирі дані. `POST /camera/upload-url` видає обмежений у часі URL для прямого PUT у S3.

## Структура

```text
lab3/
  README.md
  deploy.ps1, destroy.ps1
  emulator/      # Python, конфігурація, Dockerfile, інструкція
  functions/     # ingest, processor, history, upload та спільні модулі
  terraform/     # AWS ресурси, IAM, автоматичне створення SQL таблиці
  docs/          # ARCHITECTURE, INGEST, PROCESSING, DATA, DLQ, NOSQL, BLOB
  scripts/       # конфігурація після apply та перевірка в AWS
  tests/         # локальні перевірки без доступу до AWS
```

## Безпека, вартість, перевірка

- Ключ API генерує Terraform. Aurora Express використовує тимчасові IAM-токени через TLS із перевіркою сертифіката та імені хоста; пароля БД немає. `terraform.tfstate`, `*.tfvars`, `config.local.json` містять або можуть містити секрети — `.gitignore` і `.dockerignore` їх виключають. Не комітити локальні облікові дані чи state.
- Aurora Express створює один serverless writer автоматично. У Terraform задано 0–2 ACU та автопаузу після 5 хвилин простою; Free Plan має власні ліміти (до 4 ACU, 1 ГБ на кластер, 2 кластери/інстанси на акаунт). Версію PostgreSQL обирає AWS. Ліміти й кредити не гарантують нульової вартості; не залишати ресурси після захисту. Express використовує керований RDS internet access gateway з обов'язковою IAM-автентифікацією, а не відкритий парольний доступ. NAT Gateway, EC2, окремі VPC чи Secrets Manager не потрібні.
- CloudFormation stack — спосіб передати `WithExpressConfiguration=true` через Terraform, а не окремий постійний обчислювальний компонент. `destroy.ps1` видаляє stack, кластер та його автоматичний writer без фінального snapshot. Не створювати writer вручну.
- Для локальних тестів: `python -m pip install -r emulator/requirements.txt -r tests/requirements.txt`, потім `python -m unittest discover -s tests -v`. Перевіряють поведінку функцій з тестовими AWS та SQL клієнтами, IAM-токени, TLS і емулятор. Не замінюють реальну збірку залежностей, `terraform validate`, `apply` та `scripts/demo.py`.
- Документація AWS: [Aurora Free Tier](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-free-tier.html), [Express configuration](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/CHAP_GettingStartedAurora.AuroraPostgreSQL.ExpressConfig.html), [CloudFormation WithExpressConfiguration](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-rds-dbcluster.html).

Джерело вимог: [lab3.md](https://github.com/ovovchak/cloud_labs_2026/blob/main/lab3.md). Архітектуру та обмеження слід розуміти й уміти пояснити на особистому захисті.
