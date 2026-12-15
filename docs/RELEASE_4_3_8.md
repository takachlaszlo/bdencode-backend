# Accofil BDEncode 4.3.8 kiadási jegyzet

Újdonság: figyelmeztetés, ha veszteséges forrássávból készülne FLAC.

## A háttér

A Scarecrow UHD lemezén csak sima, 1509 kbps-os DTS 2.0 volt. A sávtervben FLAC 16 szerepelt, és a program szó nélkül elkészítette. Az ilyen FLAC nem jobb az eredetinél, a kiadás neve viszont veszteségmentes hangot sugall.

## A változás

- A sávlépésben a sáv alatt figyelmeztetés jelenik meg, ha veszteséges forrásra (DTS, DTS-HD HRA, AC-3, E-AC-3, AAC, Opus) **FLAC** vagy **FLAC 16** van kiválasztva. Ez trackerprofil nélkül is látszik.
- Aither- és nCore-profilnál a **Terv ellenőrzése** is jelzi (`lossy_to_flac`), és a Copy-t javasolja.
- 1080p-s Aither-encode-on a program veszteséges forrásnál már nem javasol FLAC 16-ot vagy E-AC-3-at.
- A figyelmeztetés nem állítja meg a munkát. Ismeretlen kodeknél nincs figyelmeztetés.

## A frissítő címe

A projekt GitHub-címe `takachlaszlo/bdencode-backend` lett. A régi `accofil` cím átirányít, de a nevet bárki beregisztrálhatja, és onnantól az ő kódja települhetne frissítésként. A telepítő, a frissítő alapértéke és a dokumentáció már az új címet használja.

A meglévő `/etc/bdencode/release-update.toml` fájlt a frissítés nem írja felül. Ezt minden gépen egyszer át kell írni:

```bash
sudo sed -i 's#github.com/accofil/bdencode-backend#github.com/takachlaszlo/bdencode-backend#' /etc/bdencode/release-update.toml
```
