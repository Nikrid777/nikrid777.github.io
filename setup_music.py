"""Run locally once to connect YouTube Music to Nikrid Radio."""
import json
import os
import subprocess
import time
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow
from requests.adapters import HTTPAdapter
from requests.exceptions import HTTPError, ConnectionError, Timeout, SSLError
from core import YT_SCOPE, music_oauth_client, read_music_likes

REPO = "Nikrid777/nikrid777.github.io"


def stage(message):
    print(message, flush=True)
    if os.getenv("RADIO_SETUP_STATUS"):
        with Path(os.environ["RADIO_SETUP_STATUS"]).open("a", encoding="utf-8") as log:
            print(message, file=log)


class GoogleTLSAdapter(HTTPAdapter):
    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = (8, 25)
        for attempt in range(6):
            try:
                return super().send(request, **kwargs)
            except SSLError as exc:
                if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                    stage("Google: проверка сертификата не пройдена.")
                    raise
                if "EOF" not in str(exc) or attempt == 5:
                    raise
                stage(f"Google TLS EOF. Повтор {attempt + 1}/5.")
                time.sleep(1 + attempt)


def github_action(args, payload=None):
    for attempt in range(4):
        result = subprocess.run(["gh", "secret", *args, "--repo", REPO],
                                input=payload, text=True, capture_output=True)
        if result.returncode == 0:
            return
        if "gh auth login" in (result.stderr or ""):
            raise PermissionError
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise SystemExit("GitHub Actions недоступен. Проверь соединение и права на репозиторий.")


def main():
    stage("Проверяю доступ к настройкам Actions.")
    try:
        github_action(["list", "--json", "name"])
    except PermissionError:
        stage("Войди в GitHub в браузере по инструкции ниже. Код вводи только на github.com.")
        subprocess.run(["gh", "auth", "login", "--hostname", "github.com", "--web",
                        "--git-protocol", "https", "--skip-ssh-key"], check=True)
        github_action(["list", "--json", "name"])
    client = json.loads(Path(__file__).with_name("client_secret.json").read_text(encoding="utf-8-sig"))["installed"]
    if client["auth_uri"] != "https://accounts.google.com/o/oauth2/auth" or client["token_uri"] != "https://oauth2.googleapis.com/token":
        raise ValueError("Unexpected Google endpoints")
    flow = InstalledAppFlow.from_client_config({"installed": client}, [YT_SCOPE], autogenerate_code_verifier=True)
    flow.oauth2session.mount("https://oauth2.googleapis.com/", GoogleTLSAdapter())
    stage("Проверяю соединение с Google до входа.")
    flow.oauth2session.get(client["token_uri"], withhold_token=True, allow_redirects=False)
    stage("Открываю Google для доступа к лайкам. Оставь это окно открытым.")
    grant = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=300,
                                  prompt="consent", access_type="offline",
                                  authorization_prompt_message="Подтверди доступ к YouTube в браузере.",
                                  success_message="Return to the Radio setup window.")
    if not grant.refresh_token:
        raise SystemExit("Google не выдал разрешение на обновление. Настройки GitHub не изменены.")
    config = dict(client_id=client["client_id"], client_secret=client["client_secret"],
                  refresh_token=grant.refresh_token)
    yt = None
    while True:
        try:
            if yt is None:
                stage("Проверяю обновление токена Google.")
                yt = music_oauth_client(dict(config, music_video_fallback=True))
            stage("Проверяю лайки YouTube Music.")
            tracks, partial = read_music_likes(yt)
            break
        except (HTTPError, ConnectionError, Timeout) as exc:
            response = exc.response
            if response is None:
                stage(f"Ошибка сети: {type(exc).__name__}")
            else:
                stage(f"YouTube Data API HTTP {response.status_code}")
                for reason in ("accessNotConfigured", "SERVICE_DISABLED", "quotaExceeded",
                               "insufficientPermissions", "youtubeSignupRequired",
                               "rateLimitExceeded", "invalidParameter", "forbidden"):
                    if reason in response.text:
                        stage(f"Причина Google: {reason}")
                        break
            if input("Повторить запрос без нового входа? [Y/n] ").strip().lower() in ("n", "нет", "н"):
                raise SystemExit("Настройки GitHub не изменены.")
            if response is not None and response.status_code == 401:
                yt = None
    if partial:
        stage(f"Найдено {len(tracks)} треков. Полный плейлист лайков YouTube Music недоступен.")
        stage("При сбое библиотеки на публичный сайт могут попасть музыкальные видео из лайков обычного YouTube (до 1000 последних лайков).")
        if input("Разрешить такой запасной импорт? [y/N] ").strip().lower() not in ("y","да","д"):
            raise SystemExit("Настройки GitHub не изменены.")
        config["music_video_fallback"] = True
    else:
        stage(f"Лайков в YouTube Music: {len(tracks)}. Проверь, что выбран нужный аккаунт.")
    if input(f"Сохранить разрешение в Actions Secrets для {REPO}? [y/N] ").strip().lower() not in ("y","да","д"):
        stage("Сохранение отменено.")
        return
    while True:
        stage("Сохраняю разрешение в GitHub Actions.")
        try:
            github_action(["set", "YTM_OAUTH"], json.dumps(config))
            break
        except SystemExit:
            stage("Нет подтверждения от GitHub.")
            if input("Повторить сохранение без нового входа? [y/N] ").strip().lower() not in ("y", "да", "д"):
                raise
    stage("YTM_OAUTH сохранён в GitHub Actions.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as exc:
        stage(str(exc))
        raise SystemExit(1)
    except Exception as exc:
        stage(f"Настройка не завершена ({type(exc).__name__}).")
        raise SystemExit(1) from None
