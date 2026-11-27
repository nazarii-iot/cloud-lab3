# Емулятор датчиків

Після `terraform apply` виконайте `python scripts/configure.py` з кореня роботи, якщо не користувалися `deploy.ps1`. Створюється `config.local.json` (не в Git). `config.json` — незасекречений шаблон; `API_BASE_URL` та `API_KEY` можуть перевизначати URL і ключ. У конфігурації задаються три різні інтервали 20–100 мс і координати. За замовчуванням 60, 80, 100 мс; камера — 20 с (діапазон 10–30 с).

```powershell
python -m pip install -r emulator/requirements.txt
python emulator/emulator.py --duration 300
```

Кожне числове вимірювання надсилається окремим HTTP POST. Незалежні таймери не чекають завершення попереднього HTTP-запиту; 32 робочі потоки, максимум 32 одночасні запити від трьох числових датчиків. Окремий контроль інтервалу перед відправкою не дозволяє потокам надсилати запити одного датчика надто часто. При перевантаженні пропуски враховуються як помилки, щоб не накопичити нескінченну чергу. Немає catch-up burst. Фактична доставка залежить від мережі, лімітів Lambda та API Gateway. Камера генерує справжній синтетичний PNG і завантажує його окремим PUT. Кожні 5 секунд журнал і фінальний підсумок містять `sent` та `errors` по кожному датчику. Ctrl+C зупиняє планування нових запитів.

## Docker (з кореня lab3)

```powershell
docker build -t lab3-emulator emulator
$env:API_BASE_URL = terraform -chdir=terraform output -raw api_url
$env:API_KEY = terraform -chdir=terraform output -raw api_key
docker run --rm -e API_BASE_URL -e API_KEY lab3-emulator --duration 300
Remove-Item Env:API_KEY -ErrorAction SilentlyContinue
```

У Docker-образ не копіюється локальна конфігурація. Процес працює від непривілейованого користувача. Для власних інтервалів можна змінити шаблон `config.json` і перебудувати образ (не вставляти секрети), або передати безпечний файл конфігурації через bind mount і `--config`. Для перевірки без AWS — тест локального HTTP сервера з `tests/test_emulator.py`.
