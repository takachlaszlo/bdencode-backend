# Accofil BDEncode 4.3.14 kiadási jegyzet

A külső kódaudit további pontjai: a valódi hibák javítása a biztonság, a feltöltés és a seed, a kódolás, a munkasor, a felület és a telepítő területén. A tévesnek bizonyult pontokhoz nem nyúltunk.

## Biztonság

- **Kulcsmentő segédprogram:** a rootként futó segéd a kulcsot a felhasználó mappájába írta, és közben követte a szimbolikus linket. Egy ugyanazon a gépen futó másik program így root jogot szerezhetett. Most minden lépés a mappa nyitott leíróján keresztül történik, linket nem követ.
- **qBittorrent címe és jelszava:** link-local, multicast és üres IP-cím nem adható meg, a hibás port is hiba. Ha a cím megváltozik, a régi jelszó azonnal nem megy többé az új címre, és a program törli.
- **Nyilvános szöveg:** az nCore-ra feltöltött MediaInfo is átmegy azon a tisztításon, amelyen az Aitheré. A naplók és a parancssorok elrejtése több jelszóformát ismer fel.
- **FFmpeg-útvonalak:** az aposztrófot vagy kettőspontot tartalmazó fájlnevek helyesen kerülnek a szűrőkbe.
- **ISO-kibontás:** a lemezkép fájlneveit szigorúan ellenőrzi, és a szóközös útvonalakat is helyesen kezeli.
- Az nCore-sütik közül csak az ncore.pro sütijeit tartja meg. A GitHub-folyamatok rögzített változatokat használnak.

## Feltöltés és seed

- **nCore:** a saját feltöltést a magyar címe alapján is megtalálja, így a feltöltés előtti ütközésvizsgálat működik, és egy bizonytalan nCore-feltöltés is átvehető.
- **Kész kiadás törlése:** a seed-mappa és a torrentfájlok is törlődnek, nem maradnak ott 50–80 GB-nyi fájlok.
- **qBittorrent:** egy hiányzó fájlú torrentet újraellenőriz és elindít. Az álló torrentet nem jelenti seedelőnek.
- 16 MiB a legnagyobb darabméret. A torrentben a fájlok sorrendje minden rendszeren azonos.
- A HDR10, HDR10Plus és DoVi jelölés nem vész el a tracker-névből. Az 1080p-s x265 kódolást az nCore-szabályok már nem kezelik UHD-ként. Az Aither leírásában nem duplázódik az összehasonlítás.

## Kódolás és ellenőrzés

- **Fejezethatárok:** a kulcskocka pontosan a fejezet első képére esik, nem egy képpel utána. Ez a trackerprofilos kódolásokat érinti. Egy még be nem fejezett ilyen kódolás egyszer újraindul.
- 20 bites forrásból is készülhet FLAC.
- Egy 6.1-es DTS-HD MA DTS-ES magja nem bukik el az ellenőrzésen.
- **Külső forrás:** a vágáson átlógó felirat nem marad kint a betoldott jeleneten. A hangsáv 44,1 kHz-es forrásból és 24 vagy 25 képes célhoz is átméretezhető. A kicserélt feliratfájlt a program észreveszi.
- Egy hibás playlist nem állítja le a teljes lemezelemzést.

## Munkasor

- A háttérben futó forrásellenőrzés hibája nem indítja újra végtelenül a kódolást, hanem hibaként jelenik meg.
- Ha a szüneteltetés egybeesik egy hibával, a worker nem áll le, és a hiba oka nem vész el.
- Egy sérült karbantartási napló nem akadályozza meg a webes felület indulását.
- A munkamappában maradt linkek nem rontják el a tárhely-kimutatást és a takarítást.
- A betelt lemezt a program nem „képfeltöltési hibának” nevezi.
- A statisztika az újrapróbált kódolást, a napló a nagyon hosszú kódolások összegzését is helyesen mutatja.

## Felület

- A varázsló 3. lépéséről üres kimeneti név esetén is tovább lehet lépni. Egyszerre csak egy alapértelmezett hangsáv lehet.
- **Trackerrendezés:** a külső magyar szinkront is figyelembe veszi (felirat és név). A felbontást a kép magassága alapján dönti el. Az LPCM-et ott alakítja FLAC-ká, ahol a tracker ezt engedi.
- **Kiadás panel:** a hangkodek, a nyelv és a felbontás a lemez adataiból jön.
- Másik munkára lépve a lapok alaphelyzetbe állnak. A magas ablakok görgethetők. A tracker-beállítások szerkesztés közben nem íródnak felül.

## Telepítő

- Csak a jelenlegi és az előző két kiadást tartja meg. Eddig minden frissítés kb. 1 GB-ot hagyott hátra.
- Egy áramszünet miatt félbemaradt csomagtelepítést a visszaállítás előtt befejez.
- A lehúzott forrásmeghajtó miatt nem marad le a webes felület.
- A rendszerindításkor root által létrehozott zárfájl nem akadályozza meg a szolgáltatások indulását.
- Az eltávolító az nCore-sütiket és a WSL-es weboldal-beállítást is törli.

A dokumentáció a 4.x működését írja le: torrent, feltöltés és seed.
