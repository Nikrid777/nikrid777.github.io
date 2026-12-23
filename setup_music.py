"""Run locally once to connect YouTube Music to Nikrid Radio."""
import json
import subprocess
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow
from core import YT_SCOPE, music_oauth_client, read_music_likes

REPO = "Nikrid777/nikrid777.github.io"


def main():
    client = json.loads(Path(__file__).with_name("client_secret.json").read_text(encoding="utf-8-sig"))["installed"]
    if client["auth_uri"] != "https://accounts.google.com/o/oauth2/auth" or client["token_uri"] != "https://oauth2.googleapis.com/token":
        raise ValueError("Unexpected Google endpoints")
    flow = InstalledAppFlow.from_client_config({"installed": client}, [YT_SCOPE], autogenerate_code_verifier=True)
    grant = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=300,
                                  prompt="consent", access_type="offline",
                                  authorization_prompt_message="Подтверди доступ к YouTube в браузере.",
                                  success_message="Return to the Radio setup window.")
    if not grant.refresh_token:
        raise SystemExit("Google не выдал разрешение на обновление. Настройки GitHub не изменены.")
    config = dict(client_id=client["client_id"], client_secret=client["client_secret"],
                  refresh_token=grant.refresh_token)
    tracks, partial = read_music_likes(music_oauth_client(config))
    if partial:
        raise SystemExit("Доступен только неполный список. Настройки GitHub не изменены.")
    print(f"Лайков в YouTube Music: {len(tracks)}. Проверь, что выбран нужный аккаунт.")
    if input(f"Сохранить разрешение в Actions Secrets для {REPO}? [y/N] ").strip().lower() != "y":
        return
    if subprocess.run(["gh", "auth", "status", "--hostname", "github.com"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        subprocess.run(["gh", "auth", "login", "--hostname", "github.com", "--web",
                        "--git-protocol", "https", "--skip-ssh-key"], check=True)
    subprocess.run(["gh", "secret", "set", "YTM_OAUTH", "--repo", REPO],
                   input=json.dumps(config), text=True, check=True)
    print("YTM_OAUTH сохранён в GitHub Actions.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Настройка не завершена ({type(exc).__name__}).") from None
