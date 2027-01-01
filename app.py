from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import shutil
import struct
import sys
import threading
import time
import uuid
import wave
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

STATIC = Path(__file__).resolve().parent / "static"
LEGACY_TRACKS = ("vocals", "drums", "bass", "other")
DISBAND_STEMS = {
    "vocals": "vocals",
    "drums": "instrumental.drums",
    "bass": "instrumental.bass",
    "guitar": "instrumental.guitar",
    "piano": "instrumental.piano",
    "other": "instrumental.other",
}
AUDIO_LIMIT = 14 * 1024 * 1024
STEM_LIMIT = 160 * 1024 * 1024
DISBAND_API = "https://api.disband.io/v1"
OPENROUTER_STT = "https://openrouter.ai/api/v1/audio/transcriptions"
TRANSCRIBE_MODEL = "openai/whisper-large-v3-turbo"
MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}
LANGS = {"stems": None, "auto": None, "ru": "ru", "en": "en"}
ACTIVE = {"queued", "splitting", "downloading", "transcribing"}


class AppError(Exception):
    pass


class CloudHTTPError(AppError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OUTBOUND = build_opener(NoRedirect())


def exchange(url, headers, payload=None, service="Disband"):
    body = payload
    if isinstance(payload, dict):
        body = json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers=headers)
    try:
        with OUTBOUND.open(request, timeout=100) as response:
            data = json.load(response)
        if not isinstance(data, dict):
            raise AppError("Облако вернуло неожиданный формат ответа.")
        return data
    except HTTPError as exc:
        messages = {
            401: f"{service} отклонил API-ключ. Проверь ключ в настройках.",
            403: f"У ключа {service} нет доступа к этой операции.",
            402: f"Для выполнения запроса проверь баланс {service}.",
            413: "Файл слишком большой для облачного запроса.",
            422: f"{service} не смог прочитать аудио или обработать запрос.",
            429: f"Достигнут лимит запросов {service}. Попробуй позже.",
        }
        raise CloudHTTPError(messages.get(exc.code, f"{service} вернул ошибку HTTP {exc.code}."), exc.code) from None
    except (URLError, TimeoutError, OSError):
        raise AppError(f"Связь с {service} прервалась. Проверь интернет и историю запросов.") from None
    except (ValueError, UnicodeError):
        raise AppError(f"Не удалось прочитать ответ {service}.") from None


class Disband:
    def __init__(self, key):
        self.headers = {"Authorization": f"Bearer {key}"}

    def run(self, source, name, saved, on_submit):
        if not saved:
            params = urlencode([
                *[("stems", stem) for stem in DISBAND_STEMS.values()],
                ("formats", "mp3"),
                ("name", name),
            ])
            headers = {**self.headers, "Content-Type": "application/octet-stream"}
            on_submit({"submitting": True})
            try:
                job = exchange(f"{DISBAND_API}/separations?{params}", headers, source)
            except CloudHTTPError as exc:
                if 400 <= exc.status < 500 and exc.status != 408:
                    on_submit(None)
                raise
            saved = {"id": job.get("id")}
            if not isinstance(saved["id"], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", saved["id"]):
                raise AppError("Disband не вернул номер облачного задания.")
            on_submit(saved)
        if saved.get("submitting"):
            raise AppError("Неизвестно, приняло ли облако запрос. Проверь историю Disband перед повтором.")
        job_id = saved.get("id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", job_id):
            raise AppError("Номер задания Disband недействителен.")
        endpoint = f"{DISBAND_API}/separations/{job_id}"
        headers = {**self.headers, "Prefer": "wait=25"}
        deadline = time.monotonic() + 1200
        while time.monotonic() < deadline:
            response = exchange(endpoint, headers)
            status = response.get("status")
            if status == "ready":
                return self.stems(response)
            if status == "failed":
                raise AppError("Disband не смог разделить песню. Проверь исходный файл и историю обработки.")
            if not status:
                raise AppError("Disband не вернул статус задания.")
            time.sleep(1)
        raise AppError("Задание долго выполняется. Кнопка «Продолжить» проверит тот же запрос.")

    @staticmethod
    def stems(response):
        files = response.get("stems")
        if not isinstance(files, dict):
            raise AppError("Disband не вернул звуковые дорожки.")
        result = {}
        for track, stem in DISBAND_STEMS.items():
            info = files.get(stem)
            if not isinstance(info, dict):
                raise AppError("Disband не вернул одну из звуковых дорожек.")
            if info.get("silent") is True:
                result[track] = None
            else:
                result[track] = stem_url((info.get("mp3") or {}).get("url"))
        return result

    def download(self, url, path):
        url = stem_url(url)
        headers = self.headers if urlsplit(url).netloc == "api.disband.io" else {}
        save_stem(url, path, headers)


def stem_url(filename):
    if not isinstance(filename, str):
        raise AppError("Disband не прислал адрес звуковой дорожки.")
    try:
        link = urlsplit(filename)
        host = link.hostname or ""
        valid = (link.scheme == "https" and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host)
                 and not host.endswith((".local", ".localhost", ".internal"))
                 and not link.username and not link.password and link.port in (None, 443))
    except ValueError:
        valid = False
    if not valid:
        raise AppError("Облако прислало недопустимый адрес звуковой дорожки.")
    return filename


def save_stem(url, path, headers):
    temp = path.with_suffix(".part")
    size = 0
    try:
        try:
            stream = OUTBOUND.open(Request(url, headers=headers), timeout=90)
        except HTTPError as redirect:
            location = redirect.headers.get("Location")
            if redirect.code not in {301, 302, 303, 307, 308} or not location:
                raise
            target = stem_url(urljoin(url, location))
            stream = OUTBOUND.open(target, timeout=90)
        with stream as response, temp.open("wb") as file:
            while True:
                block = response.read(256 * 1024)
                if not block:
                    break
                size += len(block)
                if size > STEM_LIMIT:
                    raise AppError("Облачная дорожка превышает допустимый размер.")
                file.write(block)
        with temp.open("rb") as file:
            header = file.read(12)
        if len(header) != 12 or not (header[:3] == b"ID3" or (header[0] == 255 and header[1] & 224 == 224)):
            raise AppError("Disband вернул дорожку в неожиданном формате.")
        temp.replace(path)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise AppError("Не удалось скачать дорожки из Disband. Проверь, не истёк ли срок хранения.") from None
    finally:
        temp.unlink(missing_ok=True)


def clean_words(raw):
    if not isinstance(raw, list) or len(raw) > 5000:
        raise AppError("Список слов должен содержать до 5000 записей.")
    result = []
    for row in raw:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise AppError("У каждой записи должно быть слово и две отметки времени.")
        label = " ".join(row["text"].split())
        try:
            begin = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise AppError("У слова пропущено время начала или конца.") from None
        if not label or len(label) > 100 or not (0 <= begin < end <= 7200):
            raise AppError("Время должно возрастать внутри слова и укладываться в два часа.")
        result.append({"text": label, "start": round(begin, 4), "end": round(end, 4)})
    return sorted(result, key=lambda word: word["start"])


def transcribe(path, key, language):
    if path.stat().st_size > 24 * 1024 * 1024:
        raise AppError("Дорожка голоса больше 24 МиБ. Раздели исходную песню на части.")
    payload = {
        "model": TRANSCRIBE_MODEL,
        "input_audio": {"data": base64.b64encode(path.read_bytes()).decode("ascii"), "format": "mp3"},
        "response_format": "verbose_json",
        "timestamp_granularities": ["word"],
    }
    if language:
        payload["language"] = language
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    data = exchange(OPENROUTER_STT, headers, payload, service="OpenRouter")
    words = []
    for word in data.get("words") or []:
        if not isinstance(word, dict):
            continue
        label = word.get("word") or word.get("text")
        start = word.get("start")
        end = word.get("end")
        if not isinstance(label, str) or not label.strip():
            continue
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)):
            continue
        if 0 <= start <= end < 7199:
            words.append({"text": label, "start": start, "end": max(end, start + .04)})
    if not words and str(data.get("text") or "").strip():
        raise AppError("OpenRouter прислал текст без тайминга слов. Проверь историю перед повтором.")
    return clean_words(words)


class Library:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.disband_key = os.getenv("DISBAND_KEY", "").strip()
        self.router_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        self.lock = threading.RLock()
        self.worker = ThreadPoolExecutor(max_workers=1)
        for meta in self.root.glob("*/info.json"):
            song = self.read(meta.parent.name)
            if song and song["state"] in ACTIVE:
                self.update(song["id"], state="interrupted", message="Обработка остановилась при закрытии программы.")

    def read(self, song_id):
        if not re.fullmatch(r"[a-f0-9]{32}", song_id):
            return None
        path = self.root / song_id / "info.json"
        with self.lock:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None

    def write(self, song):
        directory = self.root / song["id"]
        directory.mkdir(exist_ok=True)
        staging = directory / "info.tmp"
        staging.write_text(json.dumps(song, ensure_ascii=False), encoding="utf-8")
        staging.replace(directory / "info.json")

    def update(self, song_id, **fields):
        with self.lock:
            song = self.read(song_id)
            song.update(fields)
            self.write(song)
            return song

    def add(self, name, language, source):
        song_id = uuid.uuid4().hex
        with self.lock:
            if not self.disband_key or (language != "stems" and not self.router_key):
                raise AppError("Нужен ключ Disband. Для распознавания слов добавь ключ OpenRouter.")
            directory = self.root / song_id
            directory.mkdir()
            (directory / ("source" + Path(name).suffix.lower())).write_bytes(source)
            self.write({
                "id": song_id, "title": Path(name).stem, "ext": Path(name).suffix.lower(),
                "created": time.time(), "lang": language, "state": "queued",
                "message": "Ожидает обработки", "words": [],
            })
            self.worker.submit(self.process, song_id, self.disband_key, self.router_key)
        return song_id

    def retry(self, song_id, fresh):
        with self.lock:
            song = self.read(song_id)
            if not song or song["state"] not in {"error", "interrupted"}:
                raise AppError("Это задание сейчас нельзя продолжить.")
            if not self.disband_key or (song.get("lang") != "stems" and not self.router_key):
                raise AppError("Добавь ключи OpenRouter и Disband в настройках.")
            if fresh:
                tracks = [track for track, url in (song.get("stem_urls") or {}).items() if url]
                if tracks and all((self.root / song_id / f"{stem}.mp3").exists() for stem in tracks):
                    self.update(song_id, text_job=None)
                else:
                    for stem in DISBAND_STEMS:
                        (self.root / song_id / f"{stem}.mp3").unlink(missing_ok=True)
                    self.update(song_id, split_job=None, text_job=None, stem_urls=None)
            self.update(song_id, state="queued", message="Ожидает обработки")
            self.worker.submit(self.process, song_id, self.disband_key, self.router_key)

    def process(self, song_id, disband_key, router_key):
        directory = self.root / song_id
        provider = Disband(disband_key)
        song = self.read(song_id)
        try:
            urls = song.get("stem_urls")
            if not urls:
                self.update(song_id, state="splitting", message="Облако разделяет вокал, бас, барабаны и инструменты")
                source = None
                if not song.get("split_job"):
                    source = (directory / ("source" + song["ext"])).read_bytes()
                urls = provider.run(source, "audio" + song["ext"], song.get("split_job"),
                                    lambda job: self.update(song_id, split_job=job))
                self.update(song_id, stem_urls=urls)
            tracks = [track for track, url in urls.items() if url]
            if not tracks:
                raise AppError("Disband определил, что все дорожки пустые.")
            self.update(song_id, state="downloading", message="Скачиваем дорожки")
            for track in tracks:
                target = directory / f"{track}.mp3"
                if not target.exists():
                    provider.download(urls[track], target)
            if song["lang"] == "stems":
                self.update(song_id, state="ready", words=[], tracks=tracks, stem_urls=None,
                            message="Дорожки готовы. Текст можно добавить вручную.")
                return
            if "vocals" not in tracks:
                self.update(song_id, state="ready", words=[], tracks=tracks,
                            stem_urls=None, message="Голос не найден. Можно добавить слова вручную.")
                return
            self.update(song_id, state="transcribing", message="OpenRouter распознаёт слова и ставит метки времени")
            song = self.read(song_id)
            if song.get("text_job"):
                raise AppError("Запрос уже был отправлен в OpenRouter. Проверь историю перед повторным запуском.")
            self.update(song_id, text_job=True)
            try:
                words = transcribe(directory / "vocals.mp3", router_key, LANGS[song["lang"]])
            except CloudHTTPError as exc:
                if 400 <= exc.status < 500 and exc.status != 408:
                    self.update(song_id, text_job=None)
                raise
            message = "Готово" if words else "Дорожки готовы. Слова можно добавить в редакторе."
            self.update(song_id, state="ready", words=words, tracks=tracks, stem_urls=None, message=message)
        except AppError as exc:
            self.update(song_id, state="error", message=str(exc))
        except Exception as exc:
            print(f"Сбой обработки {song_id}: {type(exc).__name__}", file=sys.stderr)
            self.update(song_id, state="error", message="Внутренняя ошибка обработки. Проверь доступ к диску и попробуй продолжить.")

    def demo(self):
        song_id = "0" * 32
        with self.lock:
            if self.read(song_id):
                return song_id
            path = self.root / song_id
            path.mkdir(exist_ok=True)
            lyrics = [
                ("Свет над залом зажигается", 1.65),
                ("И музыка начинается", 4.45),
                ("Смотри на слова", 7.25),
                ("И пой вместе с нами", 9.55),
            ]
            words = []
            for line, start in lyrics:
                for word in line.split():
                    end = start + .15 + len(word) * .045
                    words.append({"text": word, "start": start, "end": end})
                    start = end + .09
            rate = 16000
            chords = (220, 196, 164.81, 174.61)
            for track in LEGACY_TRACKS:
                data = bytearray()
                for i in range(13 * rate):
                    t = i / rate
                    root = chords[int(t / 2.75) % len(chords)]
                    beat = t % .55
                    if track == "drums":
                        value = .18 * math.exp(-beat * 21) * math.sin(2 * math.pi * (72 * beat + 2 * (1 - math.exp(-20 * beat))))
                    elif track == "bass":
                        value = .13 * math.sin(2 * math.pi * root / 2 * t) * math.exp(-beat * 3)
                    elif track == "other":
                        value = .075 * sum(math.sin(2 * math.pi * root * ratio * t) for ratio in (1, 1.25, 1.5)) * math.exp(-beat * 4)
                    else:
                        value = .12 * math.sin(2 * math.pi * root * 2 * t) * math.exp(-(t % .275) * 14)
                    edge = min(1, t * 24, (13 - t) * 5)
                    data.extend(struct.pack("<h", int(value * edge * 32767)))
                with wave.open(str(path / f"{track}.wav"), "wb") as file:
                    file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                    file.writeframes(data)
            self.write({"id": song_id, "title": "Свет над залом · демо", "state": "ready",
                        "message": "Готово", "words": words, "created": time.time()})
        return song_id


def public(song, with_words=False):
    fields = ("id", "title", "state", "message", "created", "last_update")
    result = {name: song[name] for name in fields if name in song}
    if with_words:
        result["words"] = song["words"]
        result["tracks"] = song.get("tracks", LEGACY_TRACKS)
    return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def valid(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            self.reply({"error": "Используй адрес, открытый при запуске."}, 403)
            return False
        return True

    def begin(self, code, mime, length):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                         "media-src 'self' blob:; style-src 'self' 'unsafe-inline'")
        self.end_headers()

    def reply(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.begin(code, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def file(self, path, mime):
        if not path.is_file():
            self.reply({"error": "Файл не найден."}, 404)
            return
        self.begin(200, mime, path.stat().st_size)
        with path.open("rb") as source:
            shutil.copyfileobj(source, self.wfile)

    def do_GET(self):
        if not self.valid():
            return
        lib = self.server.library
        path = urlsplit(self.path).path
        static = {
            "/": ("index.html", "text/html"),
            "/stage": ("stage.html", "text/html"),
            "/style.css": ("style.css", "text/css"),
            "/app.js": ("app.js", "application/javascript"),
            "/shared.js": ("shared.js", "application/javascript"),
            "/stage.js": ("stage.js", "application/javascript"),
        }
        if path in static:
            name, mime = static[path]
            self.file(STATIC / name, mime + "; charset=utf-8")
        elif path == "/api/songs":
            songs = [lib.read(path.parent.name) for path in lib.root.glob("*/info.json")]
            self.reply({"songs": [public(song) for song in sorted(
                (item for item in songs if item), key=lambda item: item["created"], reverse=True)],
                "connected": bool(lib.disband_key), "transcription": bool(lib.router_key)})
        else:
            route = re.fullmatch(r"/api/songs/([a-f0-9]{32})(?:/(vocals|drums|bass|guitar|piano|other))?", path)
            song = lib.read(route[1]) if route else None
            if not song:
                self.reply({"error": "Песня не найдена."}, 404)
            elif route[2]:
                directory = lib.root / song["id"]
                if (directory / f"{route[2]}.mp3").is_file():
                    self.file(directory / f"{route[2]}.mp3", "audio/mpeg")
                else:
                    self.file(directory / f"{route[2]}.wav", "audio/wav")
            else:
                self.reply(public(song, with_words=True))

    def payload(self, limit):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise AppError("У запроса неверная длина.") from None
        if not 0 <= length <= limit:
            raise AppError("Файл больше 14 МиБ." if limit == AUDIO_LIMIT else "Слишком большой запрос.")
        data = self.rfile.read(length)
        if len(data) != length:
            raise AppError("Загрузка файла прервалась.")
        return data

    def data(self, limit=1024 * 1024):
        try:
            result = json.loads(self.payload(limit))
        except (ValueError, UnicodeError):
            raise AppError("Неверный формат запроса.") from None
        if not isinstance(result, dict):
            raise AppError("Неверный формат запроса.")
        return result

    @staticmethod
    def checked_key(value, provider):
        if value is None or value == "":
            return ""
        if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{8,512}", value.strip()):
            raise AppError(f"Вставь ключ {provider} целиком, без пробелов.")
        return value.strip()

    def do_POST(self):
        self.close_connection = True
        if not self.valid():
            return
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if self.headers.get("Origin") != origin or self.headers.get("X-Karaoke-Client") != "1":
            self.reply({"error": "Запрос доступен только из пульта."}, 403)
            return
        lib = self.server.library
        path = urlsplit(self.path).path
        try:
            if path == "/api/key":
                data = self.data(4096)
                disband_key = self.checked_key(data.get("disband"), "Disband")
                router_key = self.checked_key(data.get("openrouter"), "OpenRouter")
                with lib.lock:
                    if disband_key:
                        lib.disband_key = disband_key
                    if router_key:
                        lib.router_key = router_key
                    if not lib.disband_key:
                        raise AppError("Добавь API-ключ Disband для разделения дорожек.")
                self.reply({"connected": True})
            elif path == "/api/demo":
                self.reply({"id": lib.demo()})
            elif path == "/api/songs":
                filename = unquote(self.headers.get("X-Audio-Name", "")).replace("\\", "/").split("/")[-1]
                ext = Path(filename).suffix.lower()
                lang = self.headers.get("X-Audio-Language", "stems")
                if ext not in MIME or len(filename) > 220 or lang not in LANGS:
                    raise AppError("Выбери MP3, WAV или M4A.")
                source = self.payload(AUDIO_LIMIT)
                if not source:
                    raise AppError("Файл пустой.")
                self.reply({"id": lib.add(filename, lang, source)}, 202)
            else:
                route = re.fullmatch(r"/api/songs/([a-f0-9]{32})/(words|retry)", path)
                song = lib.read(route[1]) if route else None
                if not song:
                    self.reply({"error": "Песня не найдена."}, 404)
                elif route[2] == "retry":
                    lib.retry(song["id"], self.data().get("fresh") is True)
                    self.reply({"id": song["id"]}, 202)
                elif song["state"] == "ready":
                    words = clean_words(self.data().get("words"))
                    self.reply(public(lib.update(song["id"], words=words, last_update=time.time()), with_words=True))
                else:
                    raise AppError("Сначала дождись окончания обработки.")
        except AppError as exc:
            self.reply({"error": str(exc)}, 400)


def main():
    if sys.version_info < (3, 9):
        raise SystemExit("Нужен Python версии 3.9 или новее.")
    parser = argparse.ArgumentParser(description="Облачное караоке")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=None)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    data = args.data or Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / "CloudKaraoke"
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.library = Library(data)
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"Караоке открыто по адресу {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.library.worker.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
