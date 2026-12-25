import time
from hashlib import md5

import requests


class LastFM:
    def __init__(self, config):
        self.config = config.get("lastfm") or {}
        # any last.fm compatible service, e.g. https://fm.nic-weiss.tech/2.0/?format=json
        self.lastfm_url = self.config.get("url") or "https://ws.audioscrobbler.com/2.0/?format=json"
        self.ap_k = self.config.get("api_key") or ""
        self.ap_s = self.config.get("api_secret") or ""
        self.session_key = ""

        # without the keys or the user the scrobbling is turned off
        self.enabled = bool(self.ap_k and self.ap_s and self.config.get("user"))
        if not self.enabled:
            print("[LastFM] Disabled: set lastfm.user, password, api_key and api_secret in config.yaml")
            return

        self.get_session()

    def sign(self, data):
        data["api_key"] = self.ap_k

        keys = sorted(data.keys())
        param = [k + data[k] for k in keys]
        param = "".join(param) + self.ap_s
        api_sig = md5(param.encode()).hexdigest()

        data["api_sig"] = api_sig

        return data

    def request(self, data):
        return requests.post(self.lastfm_url, data=self.sign(data))

    def get_session(self):
        data = {
            "method": "auth.getMobileSession",
            "password": self.config.get("password"),
            "username": self.config.get("user"),
        }

        response = self.request(data=data)

        if response.status_code == 200:
            response_json = response.json()
            session = response_json.get("session", {})
            self.session_key = session.get("key", "")

            print(f"[LastFM] Auth is success")
        else:
            print(f"[LastFM] Auth is failed {response.text}")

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
        if "ws.audioscrobbler.com" not in self.lastfm_url:
            cover = self._cover_url(track)
            if cover:
                data["albumArt"] = cover

        return data

    def scrobble_track(self, track, is_retry: bool = False):
        if not self.enabled:
            return

        response = self.request(data=self._build_data_by_track(track, "track.scrobble"))

        if response.status_code != 200 and not is_retry:
            self.get_session()
            self.scrobble_track(track, is_retry=True)
            return

        if response.status_code != 200 and is_retry:
            print(f"[LastFM] Failed to scrobble track: {response.text}")
            return

        print(f"[LastFM] Track '{track['title']}' is scrobbled")

    def notify_about_playing_track(self, track, is_retry: bool = False):
        if not self.enabled:
            return

        response = self.request(data=self._build_data_by_track(track, "track.updateNowPlaying"))

        if response.status_code != 200 and not is_retry:
            self.get_session()
            self.notify_about_playing_track(track, is_retry=True)
            return

        if response.status_code != 200 and is_retry:
            print(f"[LastFM] Failed to set playing track: {response.text}")
            return

        print(f"[LastFM] Track '{track['title']}' is playing")
