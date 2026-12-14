# Prekenbot

Haalt de diensten van 2026 uit [deze playlist](https://www.youtube.com/playlist?list=PLdwFs-_0GKSG6Yxw0eGpluUo7-wUpsqKR),
transcribeert ze met Whisper `large-v3`, laat `deepseek-v4.1-flash` (Ollama cloud) bepalen waar de preek begint en eindigt,
knipt de preek uit de audio en slaat alles op in SQLite.

## Starten

```sh
cp .env.example .env        # vul OLLAMA_API_KEY in (ollama.com/settings/keys)
docker compose up -d --build
```

Open <http://localhost:8080> en druk op **Start**. Na een herstart staat hij op pauze.

### Portainer

**Stacks → Add stack → Repository**, URL `https://github.com/mdingemanse02/prekenbot`, compose path `docker-compose.yml`.
Zet onder **Environment variables**:

- `OLLAMA_API_KEY` = je key
- `DATA_DIR` = absoluut pad op de host, bijv. `/srv/prekenbot` (een relatief pad belandt in Portainers eigen stackmap)
- `TUNNEL_TOKEN` = token van je Cloudflare-tunnel

In Cloudflare Zero Trust (Networks → Tunnels → je tunnel → Public hostname) zet je de service op `http://prekenbot:8080`.
De pagina heeft geen login en iedereen met de URL kan op Start/Pauze drukken: zet er een
Cloudflare Access-applicatie op dezelfde hostname voor (Access → Applications, bijv. alleen jouw e-mailadres).

## Data (`./data`)

| Pad | Inhoud |
|---|---|
| `preken.db` | tabel `preken`: `datum`, `dominee`, `preektekst`, `lengte_min`, `audio_pad`, plus `video_id`, `titel`, `start_s`, `eind_s`, `status`, `fout` |
| `preken/` | alleen de preek, `<datum>_<video_id>.m4a` |
| `audio/` | volledige diensten |
| `transcripts/` | Whisper-segmenten per dienst (`[start, eind, tekst]`), worden nooit opnieuw gemaakt |
| `models/` | Whisper-model (~3 GB, eenmalig gedownload) |

Rijen met `status = 'skip'` zijn video's van buiten 2026. Mislukte video's (`fout`) worden elke ronde opnieuw geprobeerd;
na een ontbrekende API-key hoeft alleen de analyse over. Elk uur wordt de playlist opnieuw gescand.

## Instellingen (env)

`OLLAMA_API_KEY`, `OLLAMA_MODEL` (`deepseek-v4.1-flash`), `OLLAMA_HOST` (`https://ollama.com`),
`WHISPER_MODEL` (`large-v3`), `WHISPER_DEVICE` (`auto`), `YEAR` (`2026`), `PLAYLIST`.

Zonder GPU is `large-v3` traag: reken op enkele uren per dienst, dus ruim een week voor heel 2026.
Met een NVIDIA-GPU (zet `gpus: all` aan in `docker-compose.yml`) is het een paar minuten per dienst.
`WHISPER_MODEL=large-v3-turbo` is een veel snellere middenweg, iets minder nauwkeurig.
