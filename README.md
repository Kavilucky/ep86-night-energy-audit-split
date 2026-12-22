# Ночная ревизия дома по MQTT — эпизод 86

Учебный шаблон канала [@ByteAutomate_AI](https://t.me/ByteAutomate_AI). Сбор телеметрии раз в минуту, отдельные каналы и профили, ночной отчет в Telegram. Mosquitto + n8n + PostgreSQL + Python, Docker Compose на своем VPS без подписки на облако производителя.

```bash
git clone https://github.com/Kavilucky/ep86-night-energy-audit-split
cd ep86-night-energy-audit-split
python3 init_env.py
docker compose up -d --build
```

Полная инструкция, настройка webhook n8n, приватного канала MQTT, профилей приборов и проверка отчета находятся в [QUICKSTART.md](QUICKSTART.md). `python -m unittest -v test_core.py` запускает 38 офлайн-тестов. n8n validator прошел с 0 ошибками и 0 предупреждениями. Работу Docker, живых сервисов и реальных розеток на VPS требуется проверить самостоятельно. Пропуски телеметрии сохраняют неизвестный расход. Данные 900–1 800 ₽/мес в ролике — оценка, пример.

Секреты находятся в локальном `.env`, а MQTT работает в приватной сети. Резервные копии по правилу 3-2-1. Cloudflare Tunnel необязателен для отдельно защищенной веб-админки.

Вопросы и внедрение под ключ: @konstantin_100.
VPS: https://timeweb.cloud/r/nf413716 (партнёрская ссылка: автор получает вознаграждение; условия проверяйте при заказе).

## Лицензия
MIT.
