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

## Установка Remote-версии для VPS / VDS (0% нагрузки моделей на сервер)

На VPS/VDS не скачиваются никакие нейросети — сервер запускает лёгкий хост и выдаёт код `MIMI-RMT-...`, который вставляется в основной `mimi` на мощном ПК командой `/remote <код>`:

- **Linux / macOS VPS:**
  ```bash
  curl -fsSL https://raw.githubusercontent.com/Mimimitya/mimicode-cli/main/install-remote.sh | bash
  ```
- **Windows VDS (PowerShell):**
  ```powershell
  irm https://raw.githubusercontent.com/Mimimitya/mimicode-cli/main/install-remote.ps1 | iex
  ```
- **Запуск на сервере:** `mimi remote` (или `mimi remote --port 8765`), затем на основном ПК: `/remote MIMI-RMT-...`.

## Запуск

```bash
mimi                  # Полноэкранный TUI с выбором папки и системным проводником
mimi -d ./project     # Открыть сразу в указанной папке
mimi remote           # Запустить лёгкий Remote-хост на VPS/VDS
mimi "запрос"         # Одноразовая задача в текущей папке
mimi doctor           # Диагностика MimiAI Graphite 2.3
```

## Возможности

- **MimiAI Graphite 2.3 + флагман MimiAI Indium 2.5 (от 16 ГБ RAM) + опциональная MimiAI Vision 1-o** — 100% офлайн работа через встроенный движок `mimiai-engine` (без сторонних рантаймов), с автоматической оптимизацией под железо (SSD/RAM `mmap`, 8-bit KV-кэш, MTP speculative decoding, выбор GPU/RAM в `/config`, переключение `/model graphite|indium` и установка `/update indium`).
- **Remote VPS режим (`/remote <код>`)** — файлы и терминал выполняются на сервере, а вычисления модели идут на вашем мощном ПК.
- **Постоянный `/swarm` до `/unswarm` + пинги `@Агент`** — команда продолжает работать вместе на каждом запросе, с живым чатом `/chat` и персональными поручениями через `@`.
- **Голосовая диктовка по `F8`** и **мгновенная отмена по `Esc`**.
- **Инкрементальное обновление `/update`** — подтягивает только изменения без полной переустановки.
