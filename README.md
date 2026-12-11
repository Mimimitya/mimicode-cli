# MimiCode CLI

Кроссплатформенный полноэкранный ИИ-агент разработки для **Windows**, **macOS** и **Linux** на базе **MimiAI Graphite 2.3**.

Установщик работает **без прав администратора**, автоматически проверяет и ставит Python 3.12, `pip`, изолированное окружение, локальный движок и веса модели **MimiAI Graphite 2.3**.

## Установка одной командой

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/Mimimitya/mimicode-cli/main/install.ps1 | iex
```

### macOS и Linux (`curl`)
```bash
curl -fsSL https://raw.githubusercontent.com/Mimimitya/mimicode-cli/main/install.sh | bash
```

### macOS и Linux (если старый `curl` — через `wget`)
```bash
wget -qO- https://raw.githubusercontent.com/Mimimitya/mimicode-cli/main/install.sh | bash
```

## Запуск

```bash
mimi                  # Полноэкранный TUI с выбором папки и системным проводником
mimi -d ./project     # Открыть сразу в указанной папке
mimi "запрос"         # Одноразовая задача в текущей папке
mimi doctor           # Диагностика MimiAI Graphite 2.3
```

## Возможности

- **Только `MimiAI Graphite 2.3`** — локальная работа без облачных ключей с выбором устройства вычислений в `/config` (**Авто**, **Видеокарта GPU/VRAM**, **Оперативная память CPU/RAM**).
- **Голосовая диктовка по `F8`** — офлайн запись и вставка речи прямо в поле ввода с живым индикатором громкости.
- **Командная работа `/swarm` + `/chat`** — параллельная работа нескольких агентов с живым чатом.
- **Инкрементальное обновление `/update`** — подтягивает только изменения без полной переустановки.
- **Полноэкранный TUI** — выбор/создание папки, проводник системы, список актуальных чатов, выпадающий список команд `/` и `$`, `/permissions`, `/skill`, `/mcp`.
