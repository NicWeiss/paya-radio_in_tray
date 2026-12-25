import threading
import time
from hashlib import md5

import requests

LASTFM_URL = "https://ws.audioscrobbler.com/2.0/?format=json"

# open-fm does not check the signature, any keys fit
OPENFM_KEY = "open-fm"

REQUEST_TIMEOUT = 15


class LastFM:
    """A scrobbler of a last.fm compatible service (last.fm itself, open-fm...)"""

    def __init__(self, config, name="LastFM", default_url=LASTFM_URL, default_key=""):
        self.config = config or {}
        self.name = name
        self.lastfm_url = self.config.get("url") or default_url
        self.ap_k = self.config.get("api_key") or default_key
        self.ap_s = self.config.get("api_secret") or default_key
        self.session_key = ""

        # without the keys or the user the scrobbling is turned off
        self.enabled = bool(self.lastfm_url and self.ap_k and self.ap_s and self.config.get("user") and self.config.get("password"))
        if not self.enabled:
            print(f"[{self.name}] Disabled: not configured in config.yaml")
            return

        self.get_session()

    @property
    def is_lastfm(self):
        return "ws.audioscrobbler.com" in self.lastfm_url

    def sign(self, data):
        data["api_key"] = self.ap_k

        keys = sorted(data.keys())
        param = [k + data[k] for k in keys]
        param = "".join(param) + self.ap_s
        api_sig = md5(param.encode()).hexdigest()

        data["api_sig"] = api_sig

        return data

    def request(self, data):
        return requests.post(self.lastfm_url, data=self.sign(data), timeout=REQUEST_TIMEOUT)

    def get_session(self):
        data = {
            "method": "auth.getMobileSession",
            "password": self.config.get("password"),
            "username": self.config.get("user"),
        }

        try:
            response = self.request(data=data)
        except requests.RequestException as exc:
            print(f"[{self.name}] Auth is failed: {exc}")
            return

        if response.status_code == 200:
            response_json = response.json()
            session = response_json.get("session", {})
            self.session_key = session.get("key", "")

            print(f"[{self.name}] Auth is success")
            return

        print(f"[{self.name}] Auth is failed {response.text}")

        # wrong user or password: the next attempts are useless (and can lock
        # the account), the service is turned off until the restart
        try:
            error = response.json().get("error")
        except ValueError:
            error = None
        if error == 4:
            self.enabled = False
            print(f"[{self.name}] Disabled: wrong user or password, fix config.yaml and restart")

    @staticmethod
    def _field(item, name):
        try:
            return item[name]
        except (KeyError, TypeError, IndexError):
            return getattr(item, name, None)

    def _cover_url(self, track):
        """Cover of the album: avatars.yandex.net/.../%% -> https://.../400x400"""
        albums = self._field(track, 'albums') or []
        cover = (albums and self._field(albums[0], 'cover_uri')) or self._field(track, 'cover_uri')
        if not cover:
            return ""

        return "https://" + cover.replace("%%", "400x400")

    def _build_data_by_track(self, track, method):
        data = {
            "method": method,
            "artist": track['artists'][0]['name'],
            "track": track['title'],
            "timestamp": str(int(time.time())),
            "album": track['albums'][0]['title'],
            "sk": self.session_key,
        }

        duration_ms = self._field(track, 'duration_ms')
        if duration_ms:
            data["duration"] = str(int(duration_ms) // 1000)

        # albumArt is an extension of open-fm, last.fm itself does not know it
        if not self.is_lastfm:
            cover = self._cover_url(track)
            if cover:
                data["albumArt"] = cover

        return data

    def _send(self, track, method, done_message, fail_message):
        """Sends the track; on a failure the session is renewed and the request repeated once."""
        if not self.session_key:
            self.get_session()
        if not self.enabled or not self.session_key:
            print(f"[{self.name}] {fail_message}: no session")
            return

        for is_retry in (False, True):
            try:
                response = self.request(data=self._build_data_by_track(track, method))
            except requests.RequestException as exc:
                print(f"[{self.name}] {fail_message}: {exc}")
                return

            if response.status_code == 200:
                print(f"[{self.name}] Track '{track['title']}' {done_message}")
                return

            if is_retry:
                print(f"[{self.name}] {fail_message}: {response.text}")
                return

            self.get_session()
            if not self.enabled or not self.session_key:
                print(f"[{self.name}] {fail_message}: no session")
                return

    def scrobble_track(self, track):
        if self.enabled:
            self._send(track, "track.scrobble", "is scrobbled", "Failed to scrobble track")

    def notify_about_playing_track(self, track):
        if self.enabled:
            self._send(track, "track.updateNowPlaying", "is playing", "Failed to set playing track")


class Scrobblers:
    """Sends the plays to all configured services at once: last.fm and open-fm
    work independently, a failure of one does not touch the other."""

    def __init__(self, config):
        lastfm = dict(config.get("lastfm") or {})
        openfm = dict(config.get("openfm") or {})

        # the old config: open-fm was set by lastfm.url
        if lastfm.get("url") and "ws.audioscrobbler.com" not in lastfm["url"] and not openfm:
            openfm, lastfm = lastfm, {}

        self.items = [
            LastFM(lastfm, name="LastFM"),
            LastFM(openfm, name="OpenFM", default_url="", default_key=OPENFM_KEY),
        ]

    @property
    def enabled(self):
        return [item for item in self.items if item.enabled]

    def _each(self, method, track):
        # every service in its own thread: a slow server does not hold the player
        for item in self.enabled:
            threading.Thread(name=f'{item.name} {method}', target=getattr(item, method), args=[track], daemon=True).start()

    def notify_about_playing_track(self, track):
        self._each("notify_about_playing_track", track)

    def scrobble_track(self, track):
        self._each("scrobble_track", track)
