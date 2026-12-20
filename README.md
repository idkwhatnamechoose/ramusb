[![build](https://github.com/idkwhatnamechoose/ramusb/actions/workflows/build.yml/badge.svg?branch=main)](https://github.com/idkwhatnamechoose/ramusb/actions/workflows/build.yml)

# ramusb — RAM и VRAM как накопитель

`ramusb` превращает оперативную память (**RAM**) или память видеокарты
(**VRAM**) в накопитель, размер которого вы выбираете вручную из реально
доступного объёма. Внутри можно создавать файлы и папки и работать с ними
любыми программами.

* **Linux** — каталог, смонтированный через `tmpfs` или FUSE.
* **Windows** — отдельная буква диска (например, `R:`) через драйвер WinFsp.
* **Графический интерфейс** — `ramusb-gui.exe` в Windows и `ramusb gui` в Linux:
  выбор RAM/VRAM, размера и буквы диска мышью.

Содержимое живёт только в памяти: после отмонтирования, перезагрузки или
падения процесса данные пропадают.

```
$ ramusb
=== ramusb: RAM/VRAM как накопитель ===

Доступная память:
  [1] RAM                        доступно 12.40 GiB (всего 15.50 GiB); резерв 1.24 GiB → максимум 11.16 GiB
  [2] GPU 0: NVIDIA RTX 3060     доступно 7.80 GiB (всего 12.00 GiB); резерв 632.00 MiB → максимум 7.18 GiB

Выберите память [1]:
Размер (например 2G, 512M, 60% или Enter = 5.58 GiB):
Каталог для монтирования [/mnt/ramusb-ram]:
Бэкенд (auto/tmpfs/fuse) [auto]:
...
RAM-накопитель: /mnt/ramusb-ram; размер: 5.58 GiB; бэкенд: tmpfs
Остановить: Ctrl+C (накопитель будет отмонтирован)
```

---

## Графический интерфейс

[Скриншот окна](https://github.com/idkwhatnamechoose/ramusb/releases/latest/download/gui-screenshot.png)

В Windows запустите **`ramusb-gui.exe`** — откроется тёмное окно с карточками
RAM/VRAM, ползунком размера, выбором буквы диска и списком активных
накопителей. В Linux:

```bash
ramusb gui
```

В окне видно доступную и максимальную память, резерв системы и сколько
процентов от максимума вы выбрали. Кнопки `512M`, `1G`, `2G`, `4G`, `50%`,
`МАКС` заполняют размер, а `Создать диск` монтирует его. Активные диски
отмонтируются кнопкой в нижней панели; при закрытии окна ramusb аккуратно
остановит их.

> **Важно:** не запускайте `ramusb-gui.exe` от имени администратора. WinFsp
> создаёт букву диска в пространстве имён вызывающего процесса, поэтому
> elevated-диск не виден обычному Проводнику и `cmd`. Права администратора
> нужны только для установки WinFsp.

Графический интерфейс использует Tkinter из стандартной библиотеки Python;
готовый `ramusb-gui.exe` уже содержит всё необходимое.

## Возможности

* **RAM-диск**:
  * Linux: `tmpfs` — нативный диск ядра, максимальная скорость (нужен root);
  * Linux: собственный **FUSE**-диск — работает без root, если `tmpfs` недоступен;
  * Windows: том WinFsp с отдельной буквой диска.
* **VRAM-диск** — файловая система в памяти видеокарты (FUSE в Linux, WinFsp в
  Windows), с выделением памяти через **CUDA** (NVIDIA) или **OpenCL**
  (NVIDIA/AMD/Intel).
* **Ручной размер**: `4G`, `512M`, `1.5GiB`, `100%`, `37%` — с проверкой, что
  запрошенный объём помещается в доступную память.
* **Резерв памяти**: по умолчанию оставляется 8% RAM и 5% VRAM (не меньше
  512/256 MiB), чтобы система и другие приложения не начали задыхаться.
* **Разреженное хранение**: файл на 10 MiB занимает 10 MiB, а не весь том.
  При этом весь выбранный объём VRAM резервируется заранее (или по флагу
  `--lazy` — по мере записи).
* **Интерактивный мастер** без аргументов, понятные ошибки на русском,
  графический интерфейс и команда `ramusb doctor` для диагностики.
* **Минимум зависимостей**: CUDA/OpenCL/FUSE подключаются через `ctypes`,
  протокол FUSE реализован самостоятельно — не нужны `libfuse2`, `fusepy`,
  PyTorch и т.п. В Windows используется устанавливаемый отдельно WinFsp.
* Один и тот же движок файловой системы для RAM и VRAM: юнит-тесты и
  FUSE-интеграция без видеокарты.

## Как это работает

```
                    ┌───────────────────────────────┐
   пользователь ──► │  FUSE-диск (ramusb)           │
   (файлы, папки)   │  inode-таблица, права, dirs   │
                    └──────────────┬────────────────┘
                                   │ блоки по 64 KiB
                 ┌─────────────────┴──────────────────┐
                 ▼                                    ▼
        RAM: mmap / tmpfs                     VRAM: CUDA / OpenCL
        (ядро или userspace)                   cl_mem / cudaMalloc
```

* Файловая система хранит **метаданные** (имена, размеры, права) в обычной
  оперативной памяти, а **содержимое файлов** — блоками по 64 KiB на выбранном
  носителе.
* Для VRAM блоки лежат в сегментах по 64 MiB внутри `cl_mem`/`cudaMalloc`.
  В OpenCL размер одного буфера ограничен `CL_DEVICE_MAX_MEM_ALLOC_SIZE`,
  поэтому сегменты автоматически подстраиваются под драйвер.
* `tmpfs`-режим не использует FUSE вообще: ядро само управляет страницами и
  отдаёт максимальную скорость. FUSE-режим нужен для VRAM и для работы без root.
* В Windows вместо FUSE используется **WinFsp**: тот же движок `Volume`
  подключается к драйверу WinFsp и появляется как буква диска. Это не нативный
  RAM-диск ядра, поэтому скорость ниже, чем у `tmpfs`, но данные RAM и VRAM
  остаются в памяти и не пишутся на SSD.

### Откуда берётся доступный объём

| Память | Источник |
| --- | --- |
| RAM (Linux) | `/proc/meminfo` (`MemAvailable`) с учётом лимитов cgroup v1/v2 |
| RAM (Windows) | `GlobalMemoryStatusEx` (`ullAvailPhys`/`ullTotalPhys`) |
| VRAM (NVIDIA) | `nvidia-smi --query-gpu=memory.total,memory.free` |
| VRAM (AMD, Linux) | `rocm-smi --showmeminfo vram --json` |
| VRAM (запасной вариант) | CUDA `cudaMemGetInfo`, затем OpenCL (`CL_DEVICE_GLOBAL_MEM_SIZE`) |

Если свободный объём VRAM узнать нельзя (только OpenCL), `ramusb` честно
предупреждает об этом и считает доступным весь объём минус резерв. При
фактическом выделении драйвер всё равно вернёт ошибку, если памяти не хватит.

## Требования

### Linux

* **Python 3.9+**.
* Для FUSE: устройство `/dev/fuse` и утилита `fusermount3` (пакет `fuse3`).
  ```bash
  sudo apt install fuse3      # Debian/Ubuntu
  sudo dnf install fuse3      # Fedora
  sudo pacman -S fuse3        # Arch
  ```
* Для `tmpfs`-режима: права root (`sudo`).
* Для VRAM: драйвер NVIDIA/AMD/Intel и одна из библиотек — `libcudart` (CUDA)
  или `libOpenCL`. Проверка: `ramusb doctor`.

### Windows

* **Windows 10/11 x64**.
* Установленный **[WinFsp](https://winfsp.dev/)** (драйвер и DLL). Без него
  Windows-версия не сможет создать диск. Установка WinFsp требует прав
  администратора, после установки `ramusb` можно запускать обычным
  пользователем.
* **Готовый `ramusb.exe`** — ничего дополнительно ставить не нужно, кроме
  WinFsp. В архив уже входит Python и `winfspy`.
* Если запускать из исходников: Python **3.10/3.11** (для `winfspy` есть
  колёса; для 3.12+ используйте готовый `.exe`).
* Для VRAM: драйвер NVIDIA/AMD и OpenCL или CUDA runtime. Проверка:
  `ramusb.exe doctor`.

## Установка

### Linux

```bash
# из репозитория, в отдельное окружение (рекомендуется)
pipx install .

# или для текущего пользователя
python3 -m pip install --user .

# или просто запускать из исходников
python3 -m ramusb
```

Зависимостей нет: всё, что нужно, уже есть в стандартной библиотеке Python.

### Windows

1. Установите [WinFsp](https://winfsp.dev/) (MSI, нужен администратор).
2. Скачайте `ramusb-gui.exe` (или архив `ramusb-windows-x64.zip`) со страницы
   [Releases](https://github.com/idkwhatnamechoose/ramusb/releases/latest)
   либо из артефактов сборки **Actions → build**. Для обычной работы
   запускайте **`ramusb-gui.exe`**; `ramusb.exe` — консольная версия для
   команд `mount`, `status`, `doctor`.

Либо из исходников (Python 3.11):

```powershell
pip install -e ".[windows]"
ramusb doctor
```

Готовый `.exe` собирается автоматически в GitHub Actions (см. ниже).

## Быстрый старт

### Linux

```bash
ramusb
```

Мастер покажет доступную RAM/VRAM, максимально допустимый размер с учётом
резерва, спросит размер, каталог и способ монтирования. После монтирования
накопитель работает как обычный каталог; `Ctrl+C` отмонтирует его.

### Windows

Запустите **`ramusb-gui.exe`** (без прав администратора) и выберите память,
размер и букву диска. Диск появится в Проводнике; окно ramusb должно
оставаться открытым, пока диск нужен.

Консольный вариант:

```powershell
ramusb.exe doctor
ramusb.exe list
ramusb.exe mount ram -s 2G -p R:
ramusb.exe mount vram -s 4G -p V:
ramusb.exe status
ramusb.exe umount R:
```

`ramusb.exe` без аргументов запускает старый текстовый мастер; для GUI
используйте `ramusb.exe gui` или `ramusb-gui.exe`.

Если буква не указана, выбирается первая свободная. Можно указать и пустой
каталог вместо буквы: `-p C:\ramdisk` (каталог будет точкой монтирования
WinFsp).

### RAM-диск без root (Linux, FUSE)

```bash
ramusb mount ram --size 2G --path ~/ramdisk
# в другом терминале:
echo hello > ~/ramdisk/test.txt
ramusb status
ramusb umount ~/ramdisk
```

Процесс `ramusb` должен оставаться запущенным, пока диск нужен. Это
естественно для FUSE: он обслуживает запросы файловой системы.

### RAM-диск через tmpfs (Linux, быстрее, нужен root)

```bash
sudo env PATH="$PATH" ramusb mount ram --size 4G --path /mnt/ramusb-ram --detach
echo hello > /mnt/ramusb-ram/test.txt
sudo env PATH="$PATH" ramusb umount /mnt/ramusb-ram
```

`--detach` работает только с `tmpfs`: диск остаётся смонтированным после
завершения команды. Для FUSE и Windows этот флаг не поддерживается.

### VRAM-диск

```bash
# Linux: GPU 0, 6 GiB VRAM, FUSE, CUDA или OpenCL автоматически
ramusb mount vram --size 6G --path ~/vramdisk

# Windows: буква V:, тот же выбор провайдера
ramusb.exe mount vram --size 6G -p V:
```

`--lazy` не резервирует всю VRAM сразу: память выделяется сегментами по мере
записи данных. Это экономит VRAM, но другой процесс может занять её позже, и
запись завершится ошибкой `ENOSPC`.

### Другие примеры

```bash
ramusb list                         # что доступно и сколько можно взять
ramusb list --json                  # для скриптов
ramusb mount ram -s 60%            # 60% от доступного после резерва
ramusb mount ram -s 1.5GiB --backend fuse
ramusb mount vram -s 8G --reserve 1G
ramusb mount ram -s 2G --allow-other   # доступ другим пользователям (Linux)
ramusb status                       # смонтированные ramusb-накопители
ramusb umount /mnt/ramusb-ram --lazy
ramusb doctor                       # FUSE/WinFsp, root, GPU, CUDA, OpenCL
```

## Размеры и резерв

Поддерживаются суффиксы:

| Пример | Значение |
| --- | --- |
| `512M`, `512MiB` | 512 × 1024² байт |
| `2G`, `1.5GiB` | двоичные гибибайты |
| `500MB`, `2GB` | десятичные мегабайты/гигабайты |
| `104857600` | байты |
| `60%` | 60% от доступного **после резерва** объёма |

Размер всегда выравнивается вниз до 64 KiB (размер блока). Запросить больше,
чем `доступно − резерв`, нельзя — команда завершится с понятной ошибкой и
подскажет максимум. Резерв можно изменить:

```bash
ramusb mount ram -s 3G --reserve 256M
ramusb mount vram -s 8G --reserve 0     # на свой страх и риск
```

Значения по умолчанию:

* RAM: `max(512 MiB, 8% от всего объёма)`;
* VRAM: `max(256 MiB, 5% от всего объёма)`.

Резерв никогда не съедает весь пул: минимум 16 MiB остаётся доступным.

## Команды

```
ramusb                          интерактивный мастер
ramusb list [--json]            доступная RAM/VRAM и допустимые размеры
ramusb mount ram|vram -s SIZE   смонтировать накопитель
       [-p PATH|R:] [--backend auto|tmpfs|fuse|winfsp] [--provider auto|cuda|opencl]
       [--gpu N] [--reserve SIZE] [--lazy] [--allow-other] [--force] [--detach]
ramusb umount PATH [--lazy]     отмонтировать
ramusb status [--json]          что смонтировано
ramusb doctor                   диагностика окружения
ramusb wizard                   то же, что запуск без аргументов
```

`--force` разрешает монтирование поверх непустого каталога (его содержимое
станет недоступно, пока диск смонтирован). `--allow-other` действует только в
Linux/FUSE и требует `user_allow_other` в `/etc/fuse.conf`. В Windows `-p`
может быть буквой диска (`R:`) или путём к пустому каталогу.

## Ограничения и предостережения

* **Данные энергозависимы.** RAM- и VRAM-диск исчезают при размонтировании,
  перезагрузке, завершении процесса `ramusb`, а также при нехватке памяти,
  гибернации или сбое драйвера GPU. Не храните там единственную копию важных
  файлов, не используйте для баз данных без бэкапа.
* **Это не swap и не спасение от OOM.** Наоборот: занятая RAM-диском память
  недоступна системе. Поэтому и существует резерв.
* **VRAM-диск зависит от драйвера.** После сброса/перезапуска GPU или
  обновления драйвера данные пропадут. Другие GPU-приложения могут занять
  память, если выбран `--lazy`.
* **Остаточные данные в VRAM.** После освобождения буферов содержимое не
  затирается: оно может быть доступно другим процессам/драйверу. Не храните в
  VRAM секреты, если это критично.
* **FUSE-режим медленнее tmpfs** (контекстные переключения, копирование через
  CPU) и однопоточный: параллельные операции обслуживаются последовательно.
* **Windows-бэкенд требует WinFsp.** Это сторонний драйвер, его нужно
  установить отдельно с правами администратора. Windows-версия не использует
  нативный `tmpfs` (в Windows его нет), поэтому RAM-диск обслуживается в
  пользовательском режиме и медленнее Linux `tmpfs`.
* **Windows: только буква диска или пустой каталог.** Смонтировать поверх
  непустого каталога можно только с `--force`, содержимое будет скрыто.
  `--detach` в Windows недоступен: процесс должен работать.
* **Windows: не запускайте от администратора.** Диск, созданный elevated-
  процессом, находится в отдельном DOS-namespace и не виден обычному
  Проводнику; `ramusb status` из обычного `cmd` тоже его не покажет.
  WinFsp не требует прав администратора для монтирования.
* **Права POSIX** проверяются ядром (`default_permissions`), но поддерживаются
  только базовые операции: файлы, каталоги, чтение/запись, `truncate`, `rename`,
  `chmod`, `chown`, время. Символические и жёсткие ссылки, xattr, `fallocate`,
  блокировки файлов не поддерживаются.
* **Нет шифрования и журналирования.** Это быстрый временный накопитель, а не
  ФС для критичных данных.
* **FUSE/WinFsp-диск живёт, пока жив процесс.** Для VRAM и для RAM без root
  нельзя смонтировать и выйти. `--detach` доступен только для Linux `tmpfs`.
* **Один экземпляр на каталог/букву.** Повторное монтирование в занятый
  каталог или на занятую букву запрещено.

## Диагностика и типичные проблемы

```bash
ramusb doctor
```

* `fusermount не смог смонтировать ...` — проверьте `/dev/fuse`, пакет `fuse3`
  и права на каталог. Для `--allow-other` добавьте `user_allow_other` в
  `/etc/fuse.conf`.
* `tmpfs требует root` — запустите `sudo env PATH="$PATH" ramusb ...` или
  выберите `--backend fuse`.
* `VRAM не обнаружена` — нет `nvidia-smi`/`rocm-smi`, CUDA и OpenCL GPU.
  Проверьте драйвер; `ramusb doctor` покажет, что именно найдено.
* Windows: `WinFsp не установлен или не найден` — установите WinFsp с
  https://winfsp.dev/ и перезапустите терминал. `ramusb.exe doctor` покажет
  путь к DLL или причину ошибки.
* Windows: `диск R: уже используется` — укажите другую букву или не задавайте
  `-p`, чтобы ramusb выбрал свободную.
* Windows: `pyinstaller`/`pip` не ставит `winfspy` — используйте Python 3.11
  или готовый `ramusb.exe` / `ramusb-gui.exe` из Actions.
* Windows: диск создан, но его не видно в Проводнике — проверьте, не запущен
  ли ramusb «от имени администратора». Запустите `ramusb-gui.exe` обычным
  двойным щелчком и повторите.
* `не удалось выделить ... в VRAM` — другой процесс занял память. Уменьшите
  размер, закройте GPU-приложения или используйте `--lazy`.
* `Transport endpoint is not connected` — процесс FUSE завершился аварийно.
  Отмонтируйте принудительно:
  ```bash
  fusermount3 -uz /path/to/mount    # или: sudo umount -l /path/to/mount
  ```
* `каталог ... не пуст` — выберите пустой каталог или добавьте `--force`.
* `rmdir: Directory not empty` / `ENOTEMPTY` — сначала удалите содержимое
  каталога.

## Разработка

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check ramusb tests
ruff format --check ramusb tests
```

Тесты:

* `test_sizing.py` — разбор размеров, проценты, резерв, границы;
* `test_detect.py` — `/proc/meminfo`, cgroup, `nvidia-smi`, `rocm-smi`;
* `test_volume.py` — файловая система: блоки, дырки, `truncate`, `rename`,
  `ENOSPC`, права;
* `test_vram_device.py` — сегменты VRAM, ленивое выделение, ошибки, фиктивный
  GPU-аллокатор;
* `test_fuse_protocol.py` — структуры протокола FUSE (размеры сверяются с
  ядром);
* `test_fuse_server.py`, `test_fuse_integration.py`, `test_fuse_vram.py` —
  реальное монтирование, файловый ввод-вывод, `SIGINT`, VRAM-путь с
  фиктивным аллокатором;
* `test_cli.py`, `test_tui.py`, `test_mounts.py` — CLI, мастер, `/proc`;
* `test_windows_paths.py` — пути WinFsp и FILETIME (работает везде);
* `test_windows_winfsp.py` — реальное монтирование буквы диска в Windows
  (пропускается без WinFsp).

FUSE-тесты автоматически пропускаются, если в системе нет `/dev/fuse` или
`fusermount3`, а Windows-тесты — без WinFsp. Тест `tmpfs` запускается только
под root:

```bash
sudo env RAMUSB_TEST_TMPFS=1 .venv/bin/python -m pytest \
    tests/test_fuse_integration.py::test_tmpfs_backend
```

Windows-тесты и сборка `.exe` выполняются в GitHub Actions:

```powershell
pip install -e ".[dev,windows]"
pytest -q
```

Workflow `.github/workflows/build.yml`:

* `test-linux` — тесты и `ruff`;
* `test-windows` — установка WinFsp через Chocolatey, тесты и `doctor`;
* `build-windows` — `ramusb.exe` и `ramusb-gui.exe` через PyInstaller + zip-архив;
* `build-python` — wheel и sdist;
* `release` — при теге `v*` загружает артефакты в GitHub Release.

Скачать сборку: вкладка **Actions → build → последний запуск → Artifacts**
или страница **Releases** (там лежат `ramusb.exe`, `ramusb-gui.exe` и zip).


### Структура проекта

```
ramusb/
├── cli.py           команды, вывод, коды возврата
├── gui.py           графический интерфейс на Tkinter
├── tui.py           интерактивный мастер
├── session.py       монтирование RAM/VRAM, жизненный цикл
├── detect.py        RAM, cgroup, nvidia-smi, rocm-smi, CUDA, OpenCL
├── sizing.py        разбор/проверка размеров, резерв
├── mounts.py        /proc/self/mounts, размонтирование, статус
├── volume.py        файловая система (inode, блоки, директории)
├── devices/         интерфейс блочного устройства, RAM-устройство
├── vram/            CUDA/OpenCL через ctypes, VRAM-устройство
├── fuse/            протокол ядра и однопоточный FUSE-сервер
├── backends/        tmpfs
├── windows/         WinFsp-бэкенд, адаптер Volume → WinFsp
└── compat.py        платформенные пути, буквы дисков, geteuid
packaging/           точки входа PyInstaller, иконка ramusb.ico
.github/workflows/   CI: тесты Linux/Windows, exe, wheel, релиз
tests/               юнит- и интеграционные тесты
```

## Лицензия

MIT. См. [LICENSE](LICENSE).
