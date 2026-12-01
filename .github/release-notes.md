## English

Chromecast remote for KDE Plasma 6: playback controls, artwork, speaker groups, KDE media keys, a sleep timer, track ratings, queue viewing and optional Spotify Connect / YouTube Music integrations.

### What's new in 1.2.0

- **Like & Dislike buttons with 1-click browser sign-in**: rate YouTube Music / YouTube tracks directly by importing your existing YouTube Music session from your default browser (Firefox, Chrome, Chromium, Brave, Vivaldi, Edge, Opera, LibreWolf, Zen — no Google Cloud Console or API keys required; Google OAuth 2.0 PKCE remains available under Advanced). Also supports saving/removing tracks in Spotify Connect (`/v1/me/library`) and native Cast `USER_ACTION` where supported.
- **Direct track links**: open the active track directly in YouTube Music, YouTube or Spotify from the track context menu.
- **End-of-track sleep timer**: pause automatically when the current track finishes, with optional fade-out.
- **Quick seek & extra playback controls**: ±10s skip buttons, plus conditional playback speed, repeat and shuffle controls where supported.
- **Speaker organization**: pin favorite speakers, hide unused/offline devices and optionally follow whichever speaker starts playing.
- **Panel & shortcut upgrades**: panel right-click quick actions, optional compact panel track/volume label, expanded popup shortcuts and a dedicated `org.kcromecast.Service` (`org.kcromecast.Control`) D-Bus interface for KDE Custom Shortcuts.
- **Video tracks, queue & recovery**: audio/subtitle track switching on video Cast receivers, an up-next Queue viewer (Spotify Connect, Cast queues and YouTube Music), a Device Info diagnostics sheet, a manual "Recover playback" action and a refreshed icon.

**Requirements:** Plasma 6.0+ in the Plasma 6 series, Qt 6.6+, Python 3.11+ and a systemd user session. Verified on Plasma 6.8.3 / Wayland with Technics SC-C30 speakers and YouTube Music Cast. Older Plasma 6 versions are an API target, not a tested matrix.

**Install:** download the source ZIP, extract it, and run `bash install.sh`, or use the one-command installer in the README. The `.plasmoid` alone needs the companion service.

[English README](https://github.com/military1/KCromecast#readme)

## Русский

Пульт Chromecast для KDE Plasma 6: управление воспроизведением, обложки, группы колонок, системные клавиши KDE, таймер сна, оценки треков, очередь воспроизведения и дополнительные интеграции YouTube Music и Spotify Connect.

### Новое в 1.2.0

- **Кнопки «Нравится» и «Не нравится» в один клик**: оценка треков YouTube Music / YouTube за счёт импорта уже открытой сессии из вашего браузера по умолчанию (Firefox, Chrome, Chromium, Brave, Vivaldi, Edge, Opera, LibreWolf, Zen — без Google Cloud Console и API-ключей; Google OAuth 2.0 PKCE доступен в расширенных настройках). Также поддерживаются сохранение треков в Spotify Connect (`/v1/me/library`) и нативный Cast `USER_ACTION` на совместимых приёмниках.
- **Прямое открытие трека**: переход к текущему треку в YouTube Music, YouTube или Spotify прямо из контекстного меню.
- **Таймер «До конца трека»**: автоматическая пауза по окончании текущей композиции с возможностью плавного затухания громкости.
- **Быстрая перемотка и доп. управление**: кнопки ±10 сек, а также скорость воспроизведения, повтор и перемешивание — когда их поддерживает приёмник.
- **Порядок в списке колонок**: закрепление и скрытие устройств, плюс режим автопереключения на активную колонку.
- **Панель и горячие клавиши**: быстрые действия по правому клику на значке, опциональная подпись трека/громкости в панели, расширенные клавиши окна и отдельный D-Bus-интерфейс `org.kcromecast.Service` (`org.kcromecast.Control`) для пользовательских комбинаций KDE.
- **Дорожки, очередь и восстановление**: переключение аудиодорожек и субтитров на видеоприёмниках Cast, просмотр очереди (Spotify Connect, Cast и YouTube Music), окно сведений об устройстве, ручное действие «Восстановить воспроизведение» и обновлённый значок.

**Требования:** Plasma 6.0+ в пределах ветки 6, Qt 6.6+, Python 3.11+ и пользовательский systemd. Проверено на Plasma 6.8.3 / Wayland с Technics SC-C30 и YouTube Music Cast. Более ранние версии Plasma 6 — целевой уровень API, а не проверенная матрица.

**Установка:** распакуйте архив исходников и выполните `bash install.sh` либо используйте одну команду из README. Одному файлу `.plasmoid` нужна отдельно установленная фоновая служба.

[Описание на русском](https://github.com/military1/KCromecast/blob/main/README.ru.md)
