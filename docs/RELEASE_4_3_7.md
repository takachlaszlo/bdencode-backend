# Accofil BDEncode 4.3.7 kiadási jegyzet

Javítás: az automatikus képfeltöltés elakadása túl nagy kép vagy visszautasító képtárhely miatt.

## A hiba

A Scarecrow UHD kódolásánál az ImgBB egyetlen képet utasított vissza: a 32,7 MB-os képernyőképet („File too big - max 32 MB”). Addigra 39 kép már fent volt, ezért a munka megállt. Az újraindított automatikus feltöltés megint az ImgBB-t választotta. Utána a Catbox HTTP 412 választ adott, végül a Freeimage vette át a képeket.

- A BDEncode az ImgBB 32 MB-os korlátját 33 554 432 bájtnak vette. Az ImgBB egy 31 465 345 bájtos képet elfogadott, egy 32 734 885 bájtosat visszautasított: a korlátja 32 000 000 bájt.
- Ha a képtárhely végleg visszautasította az első képet, az automatikus mód nem próbálta a következő tárhelyet.
- A Catbox és a Freeimage indoklása nem került a hibaüzenetbe.
- A kész MKV másolása és ellenőrzése a „Képfeltöltés és lezárás” lépés alatt futott, folyamatjelző nélkül. Nagy fájlnál ez percekig beragadt feltöltésnek látszott.

## A javítás

- Az ImgBB korlátja 32 000 000, a Freeimage-é 64 000 000 bájt. Az automatikus mód kihagyja azt a tárhelyet, amelyikre a legnagyobb kép nem fér fel.
- Mindig a legnagyobb kép megy fel elsőként. Ha egy tárhely a mérete miatt visszautasítja, még semmi sincs ott, és a teljes csomag a következő tárhelyre kerül.
- Automatikus módban az első kép végleges visszautasítása után a következő tárhely jön. A kihagyott tárhely és az indoklása bekerül a munka eseményei közé. Ha mindegyik visszautasítja, a munka ellenőrzést kér, és felsorolja az indoklásokat. Kézzel választott tárhelynél nincs váltás.
- A hibaüzenet tartalmazza a Catbox és a Freeimage szöveges válaszát is, a kulcsok nélkül.
- „A kész kiadás másolása” külön lépés, folyamatjelzővel.
- A felület `react-router` függősége 8.3.0-ról 8.5.1-re frissült a közzétett biztonsági hibák miatt.

## Ellenőrzőlista

1. `GET /api/v1/capabilities` `backend_version`: `4.3.7`.
2. A következő UHD munka végén a „Képfeltöltés” után külön lépésként látszik „A kész kiadás másolása”.
