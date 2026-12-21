# Prekenbot

Haalt de diensten van 2026 uit [deze playlist](https://www.youtube.com/playlist?list=PLdwFs-_0GKSG6Yxw0eGpluUo7-wUpsqKR),
transcribeert ze met Whisper `large-v3-turbo` (whisper.cpp, op de GPU via Vulkan), laat `deepseek-v4.1-flash` (Ollama cloud) bepalen waar de preek begint en eindigt,
knipt de preek uit de audio en slaat alles op in SQLite.

## Starten

```sh
cp .env.example .env        # vul OLLAMA_API_KEY in (ollama.com/settings/keys)
docker compose up -d --build
```

Open <http://localhost:8585/prekenbot> (of de knop **Prekenbot** op de beginpagina) en druk op **Start**. Na een herstart staat hij op pauze.

### Portainer

**Stacks → Add stack → Repository**, URL `https://github.com/mdingemanse02/prekenbot`, compose path `docker-compose.yml`.
Zet onder **Environment variables**:

- `OLLAMA_API_KEY` = je key
- `DATA_DIR` = absoluut pad op de host, bijv. `/srv/prekenbot` (een relatief pad belandt in Portainers eigen stackmap)
- `TUNNEL_TOKEN` = token van je Cloudflare-tunnel

In Cloudflare Zero Trust (Networks → Tunnels → je tunnel → Public hostname) zet je de service op `http://prekenbot:8080`.
De pagina heeft geen login en iedereen met de URL kan op Start/Pauze drukken: zet er een
Cloudflare Access-applicatie op dezelfde hostname voor (Access → Applications, bijv. alleen jouw e-mailadres).

## Vergaderingen transcriberen

Op <http://localhost:8585> upload je zelf audio (alles wat ffmpeg leest: m4a, mp3, wav, ogg, video, ...).
Die gaat door dezelfde Whisper op de videokaart en komt terug als tekst met tijdstempels, om te bekijken, kopiëren of als `.txt` te downloaden.
Met ✎ pas je de titel aan (standaard de bestandsnaam); de download heet dan ook zo.
Uploads gaan in stukken van 16 MB, dus ook grote bestanden komen door de Cloudflare-tunnel. Er draait één Whisper per apparaat:
is de GPU-whisper van de prekenbot een dienst aan het transcriberen, dan wacht de upload tot die klaar is (en andersom).
Na een herstart gaan onafgemaakte transcripties vanzelf verder. Ook hier geldt: zonder Cloudflare Access kan iedereen met de URL de teksten lezen.

## Data (`./data`)

| Pad | Inhoud |
|---|---|
| `preken.db` | tabel `preken`: `datum`, `dominee`, `preektekst`, `lengte_min`, `audio_pad`, plus `video_id`, `titel`, `start_s`, `eind_s`, `status`, `fout` |
| `preken/` | alleen de preek, `<datum>_<video_id>.m4a` |
| `audio/` | volledige diensten |
| `transcripts/` | Whisper-segmenten per dienst (`[start, eind, tekst]`), worden nooit opnieuw gemaakt |
| `preken.db` | tabel `titels`: aangepaste titels van geüploade audio (`id`, `titel`) |
| `models/` | Whisper-model (~3 GB, eenmalig gedownload) |
| `vergaderingen/` | teksten van geüploade audio, `<ms>-<taal> <bestandsnaam>.txt` |
| `uploads/` | geüploade audio tot de transcriptie klaar is, daarna verwijderd |

Rijen met `status = 'skip'` zijn video's van buiten 2026. Mislukte video's (`fout`) worden elke ronde opnieuw geprobeerd;
na een ontbrekende API-key hoeft alleen de analyse over. Elk uur wordt de playlist opnieuw gescand.

## Instellingen (env)

`OLLAMA_API_KEY`, `OLLAMA_MODEL` (`deepseek-v4.1-flash`), `OLLAMA_HOST` (`https://ollama.com`),
`PORT` (`8585`), `WHISPER_MODEL` (`large-v3-turbo`), `CPU_THREADS` (alle threads min 4), `YEAR` (`2026`), `PLAYLIST`.

## GPU

Whisper draait via Vulkan, dus ook op oudere AMD-kaarten (RX 400/500, Vega, RX 5000) waar ROCm niet werkt,
en op Intel en NVIDIA. De compose-file geeft `/dev/dri` door; haal dat weg op een server zonder videokaart,
dan draait het (traag, uren per dienst) op de CPU. In de containerlog zie je bij de start van een transcriptie
`ggml_vulkan: Found 1 Vulkan devices` als de kaart gevonden is.

Kaart met 4 GB geheugen? Zet `WHISPER_MODEL=large-v3-q5_0` (past wel, nauwelijks minder nauwkeurig).
`WHISPER_MODEL=large-v3` is nauwkeuriger, maar op een RX 580 een stuk trager.

Naast de GPU transcribeert een tweede whisper op de processor, met `CPU_THREADS` threads en lagere prioriteit.
Op elk kaartje staat of het op de GPU of de CPU loopt. `CPU_THREADS=0` zet dit uit (verstandig zonder videokaart).
