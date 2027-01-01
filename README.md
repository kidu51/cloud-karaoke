# Cloud Karaoke

Prepare a backing track, mix individual parts, and put the lyrics on a second screen. A local Python app serves the operator console and the audience view. The interface is in Russian.

[Инструкция на русском](README.ru.md) · [Offline tests](tests/test_app.py) · [Audio pipeline](app.py)

![Processing paths for the offline demo, stem separation and optional word timing](docs/pipeline.svg)

## Try the offline demo

Use Python 3.9 or newer and a recent Chrome or Edge. The server uses only the Python standard library. Run the following in the project directory.

```sh
python3 app.py
```

On Windows use `py -3 app.py` or `Start-Karaoke.bat`. On macOS you can also use `bash Start-Karaoke.command`.

1. Select **«Открыть демо»**. The app creates a short local demo, with synthetic guide tones and timed words.
2. Select **«Экран зала»** and move that window to a projector. Keep both windows in the same browser profile.
3. Start playback, adjust the faders and toggle the guide channel. Use the individual track links to download stems.
4. Edit word timings or export a backing mix. Video recording takes the duration of the song. Keep the console visible during capture.

Stop the server with Ctrl+C. To use a different local folder and port, run `python3 app.py --data /path/to/your/library --port 8766 --no-browser` and open the printed address.

## Process your own recording

Only upload audio you are entitled to process. Confirm the provider and potential cost before sending a file. The default mode requests separate tracks only.

| Choice | What leaves the computer | Credentials |
| --- | --- | --- |
| Offline demo | Nothing | None |
| «Только дорожки» | Original audio goes to Disband | Disband key |
| «Слова» | Original audio goes to Disband. The vocal stem goes to OpenRouter for timed transcription. | Both keys |

Open **«Облачные настройки»** or provide `DISBAND_KEY` and, optionally, `OPENROUTER_API_KEY` in the server environment. Enter keys on your own machine only. UI keys last for the server process. The app never writes them to the song metadata.

- Add MP3, WAV or M4A files up to 14 MiB each. Embedded metadata may be present in the upload.
- The Disband adapter requests vocals, drums, bass, guitar, piano and other instruments. Silent parts are skipped. Separation runs on the provider's infrastructure.
- Optional word timing uses the OpenRouter transcription adapter. The editor also accepts manual word times.
- Download individual MP3 stems, mix a WAV backing track, or record a 720p MP4 or WebM, depending on browser support.

Live provider availability, billing and output formats can change. If a cloud request is interrupted, check the provider dashboard before retrying. **«Запустить заново»** can incur another charge.

## Local data and privacy

The server listens on 127.0.0.1. Use a trusted computer. Other local users or processes may be able to read the library. Do not expose the port to the internet.

Recordings, stems, words, job state and temporary download links may be stored in the library. Keep it outside the checkout. The default folder is `%LOCALAPPDATA%\\CloudKaraoke` on Windows and `~/.local/share/CloudKaraoke` on macOS. Stop the app before removing local data. Remote providers manage their own copies.

## Development

```sh
python3 -B -m unittest discover -s tests -v
```

Tests cover the local web server, demo stems, metadata, word timing, mock separation and transcription, and recovery after an interrupted request. They never call a paid service. A live provider session, playback on physical displays and browser video export require separate checks.

Contributions are welcome, especially provider fixtures and accessible controls. Please include the OS, browser version and a minimal reproduction. Do not attach songs, API keys, signed URLs or private logs.

[MIT license](LICENSE) · © 2027 Kirill Dugan
