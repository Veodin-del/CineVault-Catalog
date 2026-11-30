# CineVault Auto-Catalog (Öffentliches Katalog-Repository)

Dieses separate, **öffentliche** GitHub-Repository versorgt die **CineVault Android-App** vollautomatisch mit neuen Filmen, Serien und aktualisierten IMDb-Kritikwertungen — komplett ohne Akkuverbrauch am Smartphone.

## Inhalt
- `catalog.json` – Die zentrale Katalog-Datei, die von CineVault max. 1× pro Tag (oder per Button) geladen wird.
- `builtin_seed.json` – Referenzliste der 480 eingebauten CineVault-Titel (verhindert Duplikate & ermöglicht den automatischen IMDb-Kritik-Abgleich).
- `scripts/update_catalog.py` – Automatisches Python-Skript (nur Standardbibliothek, keine Fremdpakete).
- `.github/workflows/update-catalog.yml` – GitHub Action, die jeden Sonntag um 04:00 UTC (und jederzeit manuell unter **Actions → Run workflow**) läuft.

## Datenschutz
Dein eigentliches App-Repository (`CineVault`) mit Quellcode und `cinevault-local.keystore` bleibt **Private**. In diesem Repository liegen ausschließlich öffentliche Film- & Seriendaten.
