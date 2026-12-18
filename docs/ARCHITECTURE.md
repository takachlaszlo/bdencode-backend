# Architecture

Az API és a worker külön systemd folyamat. Közös állapotuk SQLite WAL adatbázis. Két külön részleges egyedi index védi az egyetlen aktív scan sávot és az egyetlen aktív encode sávot, ezért versenyhelyzetben sem indulhat két scan vagy két encode. A két sáv egymás mellett futhat, és ugyanazon systemd CPU-kereten osztozik.

A React/Vite frontend nem külön szerverfolyamat: verziózott statikus release-ként kerül a `/var/www/bdencode/releases/<id>/encoder` könyvtárba. Nginx ugyanazon Basic Auth védelem alatt szolgálja ki a `/encoder/` SPA-t, és a `/encoder/api/` kéréseket a loopback FastAPI felé továbbítja. A `/var/www/bdencode/current` symlink cseréje atomikus, és az app/tool pointerekkel, nginx konfigurációval együtt az installer tartós rollback-snapshotjának része.

```text
QUEUED → SCANNING → AWAITING_SELECTION → READY → ENCODING → MUXING
                                                    ↓
COMPLETED ← UPLOADING ← COMPARISON ← QC ←───────────┘
                 ↘ UPLOAD_FAILED
valamennyi aktív szakaszból: NEEDS_REVIEW / FAILED / CANCELLED
```

`AWAITING_SELECTION` nem blokkolja a további lemezek scanjét, a `READY` pedig teljesen beállított, kódolásra váró munkát jelent. `NEEDS_REVIEW` és `UPLOAD_FAILED` megtartja a már elfoglalt encode sávot: egy későbbi job nem előzheti meg a még le nem zárt encode-ot.

## Queue control plane

A 2.1 nem terheli új pipeline-állapotokkal a médiamunkafolyamatot. Minden job a tartós `state` mellett külön, ortogonális `control_state` értéket tárol:

```text
RUNNING → PAUSE_REQUESTED → PAUSED → RUNNING
   └──────────────→ CANCEL_REQUESTED → state=CANCELLED, control=RUNNING
```

Az API csak a kérést commitolja, ezért aktív folyamatnál `202 Accepted` után még `PAUSE_REQUESTED` vagy `CANCEL_REQUESTED` látható. A process runner rövid időközönként olvassa ezt az állapotot, a teljes process groupnak TERM-et, szükség esetén KILL-t küld, kitakarítja a nem hiteles részleges outputot, és csak ezután végzi el a worker acknowledgementet. A job pipeline-állapota pause alatt nem változik; folytatáskor a már igazolt checkpointok újrahasználhatók, a megszakított szakasz pedig újrafuthat.

A `control_revision` külön optimista zárolás a pipeline `version` mellett. Így egy vezérlőgomb nem ütközik szükségtelenül progressfrissítéssel, de egy elavult vezérlőkérés `409` választ kap. A vezérlési request/ack minden lépése eseményt ír.

A scan- és encode-sáv részleges unique indexe `control_state != 'PAUSED'` feltételt használ. Emiatt a kérés önmagában nem engedi el a sávot; csak a worker által visszaigazolt `PAUSED`. Egy másik job ezután elfoglalhatja a sávot. A `POST /continue` tranzakcióban visszaállítja a `RUNNING` állapotot, ezzel egyidejűleg újra megpróbálja megszerezni a megfelelő unique lane-t; foglalt sávnál atomikusan `409 QueueBlockedError` történik.

Az API v1 történeti `POST /jobs/{id}/resume` útvonala kizárólag `NEEDS_REVIEW` elfogadását jelenti. A pause folytatásának egyértelmű útvonala `POST /jobs/{id}/continue`.

## Storage lifecycle and deletion

A karbantartás először fail-closed tárhelyriportot készít a job közvetlen, engedélyezett kategóriáiról. Symlink, Windows reparse/junction, rootból kilépő feloldás vagy futás közbeni identitásváltozás megszakítja a műveletet. A `COMPLETED` job `temporary` cleanupja csak a privát ideiglenes munkaterületet mozgatja atomi módon az adott root pontos `.trash` könyvtárába, onnan törli véglegesen, majd karbantartási eseményt rögzít. A completed release nincs a cleanup célpontlistáján.

A job purge és a completed release törlése szándékosan két külön capability:

- a job purge terminális job rekordját, privát workspace-ét és privát release kitjeit távolítja el, de `preserve_release=true` kötelező;
- az `UNKNOWN` és a `PUBLISHED` állapot, valamint a nem `REJECTED` qBittorrent-receipt vagy publication receipt auditrekordja egyszerű preparation-/jobtörléssel nem veszhet el;
- a completed release törléséhez a kimeneti név és az MKV SHA-256 hashének külön megerősítése, továbbá az összes preparation pontos `{id: version}` snapshotja kell; `UNKNOWN` vagy `PUBLISHED` állapot, illetve nem `REJECTED` qBittorrent- vagy publication receipt esetén explicit force is szükséges;
- minden takarítás és törlés tartós SQLite maintenance intenttel indul, determinisztikus karanténba mozgat; a domainmutáció ugyanabban a DB-tranzakcióban jelöli `COMMITTED`-nek, ezért crash után a startup recovery a nem commitolt célpontokat visszaállítja, a commitoltakat pedig idempotensen véglegesíti;
- a snapshot kulcs- és verzióhalmazát ugyanaz a DB write tranzakció ellenőrzi újra, amely a preparation rekordokat és a completed release audit eseményét módosítja; egy közben létrejött vagy átállt rekord még a commit előtt konfliktust okoz;
- aktív release build, torrentkészítés, dupe check, feltöltés vagy seed alatt sem a kapcsolódó job, sem a release nem törölhető.

## Release preparation

A release-előkészítés a médiapipeline után futó, külön verziózott és eseménynaplózott állapotgép. Minden profil csomagot készít; a beépített `aither` és `ncore` profil (4.0-tól) ezen felül torrentet készít, dupe checket futtat a tracker saját keresőjével, feltölt, és qBittorrentben seedel (`release_publish.py`, `trackers/`, `qbittorrent.py`). Minden lépést a kezelő indít; a kódolás után semmi nem indul automatikusan. Profilfájlban megadott más profil csak csomagot és – beállított endpoint esetén – dupe checket kap.

```text
NOT_PREPARED / FAILED → PREPARING → READY ⇄ BUILDING_TORRENT
                                 └→ NEEDS_REVIEW
READY / NEEDS_REVIEW / UNKNOWN → SEEDING_CHECK → READY_TO_PUBLISH
                                              ├→ NEEDS_REVIEW
                                              └→ UNKNOWN
NEEDS_REVIEW → READY_TO_PUBLISH          (indokolt továbbengedés)
READY_TO_PUBLISH → PUBLISHING → PUBLISHED → SEEDING → PUBLISHED
                       ├→ READY_TO_PUBLISH   (biztos elutasítás)
                       └→ UNKNOWN            (bizonytalan válasz)
NEEDS_REVIEW → PUBLISHED                 (bizonytalan feltöltés felismerése)
```

A `BUILDING_TORRENT` a torrentkészítés lease-e: a `seeding/<azonosító>/` mappába hardlinkelt MKV-ból privát torrent készül, a forrás-címke és az announce URL a `trackers/aither.py`, illetve `trackers/ncore.py` állandója; siker és hiba esetén is `READY` a vége (hibánál `error` mezővel). A dupe check csak kész torrent után indul. A `SEEDING_CHECK` a dupe check lease-e, a `READY_TO_PUBLISH` a tiszta (`CLEAR`) vagy a kezelő által indoklással továbbengedett eredmény; a nevük a 2.x adatbázissal való kompatibilitás miatt maradt. A `PUBLISHING` a feltöltés lease-e: a kérés csak egyszer megy ki; elutasításnál `READY_TO_PUBLISH`, nem egyértelmű válasznál `UNKNOWN` lesz az állapot. `UNKNOWN` után a dupe check újra megnézi a trackert; ha pontosan azonos nevű találatot ad, a kezelő a feltöltést `PUBLISHED`-ként ismerheti el, hálózati kérés nélkül. Elfogadott feltöltés után a `SEEDING` lease letölti a tracker saját torrentjét, ellenőrzi, hogy ugyanazt az adatot írja-e le, és hozzáadja a qBittorrenthez; az eredmény (siker vagy hiba) a `qbittorrent_receipt`-be kerül, az állapot pedig visszatér `PUBLISHED`-re, ahonnan a seed kézzel újraindítható.

A preparation létrehozásakor a service újra bizonyítja, hogy a job `COMPLETED`, pontosan egy regisztrált MKV outputja van, a fájl a completed root közvetlen `Release/Release.mkv` struktúrájában található, és a fájl mérete/hash-e egyezik az artifacttal, valamint a 2-es sémájú owner rekorddal. A rekord ehhez a payloadhashhez és a teljes trackerprofil kanonikus digestjéhez kötődik. Nemcsak a validate/build preflight, hanem a profilfájl dupe-check endpointjánál közvetlenül a hálózati kérés előtt is újra lefut a profile-digest ellenőrzés és a completed job/payload tulajdonos–útvonal–méret–hash bizonyítása. A torrentkészítés ugyanezt a payloadbizonyítást futtatja a hardlink előtt, a feltöltés pedig a küldés előtt ellenőrzi, hogy a torrentfájl SHA-256-ja nem változott, és a `seeding` mappa még ugyanarra a completed MKV-ra mutat. Bármely eltérés a hálózati kérés előtt fail-closed hibát okoz.

A profilfájl root által kezelt, szigorú JSON. A publikus profilválasz csak policyt (képszám-korlátok), a dupe-check képességet és a digestet közli. Ettől külön biztonsági tartomány a fix dupe-check endpoint: URL-je credential-, query- és fragmentmentes, explicit host-allowlisthez kötött és HTTPS. A hozzá tartozó API-token kizárólag systemd credentialből olvasható; a telepítő a fix `tracker-aither-api-token` credentialt köti az API szolgáltatáshoz, egyedi trackercredential külön, nem kezelt `bdencode-api.service.d/tracker-local.conf` drop-inba kerül, nem a frissítéskor újragenerált `credential.conf` fájlba. A beépített `aither` és `ncore` feltöltési útja nem a profilfájlból dolgozik: a tracker címe, announce URL-je és forrás-címkéje a `trackers/` modulok állandója, a belépési adatok (`tracker-aither-api-token`, `tracker-ncore-cookies`, `qbittorrent-password`) a Rendszer lapról, a credentials segédprogramon át kerülnek titkosított systemd credentialbe, a qBittorrent címe és felhasználóneve pedig a tracker-beállításokba. Ezért a profilfájl 3.0 előtti torrentmezői (announce URL, `source`, darabméretek), a `publish_endpoint` és a `qbittorrent` szakasz ma is opcionális és használatlan: egy régi profilfájl velük is betöltődik és validálódik. Egy régi profilban maradt announce URL személyes passkeyt tartalmazhat, ezért a fájl továbbra is root-only.

A builder a privát `release-kits/<preparation-id>/` csomagot készíti (manifest schema 2): sanitizált MediaInfo, NFO, BBCode, encode-oldali ellenőrzött screenshotok, checksumok és az egészet kötő kanonikus manifest, amely a `Release.Name/Release.Name.mkv` payload méretét és SHA-256 hashét rögzíti. A csomag nem kerül a publikus completed fába. A 4.x torrent nem a csomagba, hanem a `seeding` gyökér alá kerül. A 3.0 előtti (schema 1) csomagok torrentet és feltöltési kérést is tartalmaznak; a verifikáció mindkét sémát ismeri, így a régi csomagok ellenőrizhetők és törölhetők.

A dupe check (profilendpointon) és a feltöltés bizonytalan válasznál `UNKNOWN` receipt/állapottal zárja le az automatikus utat: a rendszer nem ismétli meg a távoli kérést. A beépített profilok dupe checkje a tracker lekérdezését még az állapotváltás előtt végzi, így elérhetetlen tracker semmit nem változtat.

Az API-folyamat indulásakor egyszer lefutó crash recovery a félbemaradt `PREPARING` lease-t `FAILED` állapotba teszi, és az árva build-staging könyvtárakat karanténon keresztül eltávolítja. A félbemaradt `BUILDING_TORRENT` visszakerül `READY`-be. A félbemaradt `SEEDING_CHECK`, `SEEDING` és `PUBLISHING` lease `UNKNOWN` állapotba kerül, mert a távoli hatás nem dönthető el lokálisan; kivétel a `SEEDING`, ha a publication receipt már `PUBLISHED`: ekkor a feltöltés biztosan megtörtént, és csak a seed maradt nyitva, így `PUBLISHED` lesz. `UNKNOWN` és `PUBLISHED` auditállapot; normál preparation-törlés nem távolíthatja el őket, recovery pedig soha nem indít automatikus hálózati retryt.

## Video evidence

Két összehasonlítási réteg készül:

1. `REFERENCE_ALIGNED`: a forrásból a beállított VapourSynth-forrással (alapból L-SMASH, választhatóan BestSource) dekódolt, tényleges encode előtti crop/IVTC/deinterlace eredmény;
2. `ENCODE_DECODED`: a végleges, már muxolt MKV `v:0` sávjából dekódolt, azonos presentation frame.

A kodek-összehasonlítás e két réteg között történik. Az I/P/B kategória mindig a kész encode frame típusa. Progresszív forrásnál a source bitstream frame típusa is kötelezően egyezik. Időbeli szűrés után a reference tömörítetlen, ezért ott source bitstream-típus nem értelmezhető, de ugyanazon reference index és a valós `vspipe --info` FPS-ből számított PTS kötelező.

A frame-kiválasztás nem készít teljes fájlos `ffprobe -show_frames` indexet. A worker rövid, korlátozott időablakokat vizsgál, azokból választ időben elosztott képeket, és csak a kiválasztott indexeket dekódolja. Alapértelmezés: összesen 24 pár, 8 I-, 8 P- és 8 B-frame; a `comparison_pair_count` 20 és 50 közötti érték lehet. Ha valamelyik kategória a bounded mintából nem igazolható, a comparison nem minősül teljesnek.

A mintavételes képminőség-QC-tól független teljességi réteg a végső videó összes packetjét vizsgálja. A reference képkockaszámnak és a final packet-számnak pontosan egyeznie kell; a PTS-ek rendezve egyediek és legfeljebb 1 ms hibával a racionális CFR-rácson vannak, a packetekből mért végpont és a playlist időtartama pedig legfeljebb két képkockával térhet el. A tömörített payload hash és a normalizált `PTS/DTS/duration/size` sorozat együtt bizonyítja, hogy a mux nem módosította sem a bitfolyamot, sem a belső időzítést. Copy audio/felirat esetén ugyanez a bizonyítás a reference → sidecar → final teljes láncra kiterjed.

PNG-n kívül JPEG/WebP/resizing nem használható. A megosztott reference/encode PNG-k a teljes képet érintetlenül hagyó, külön fekete fejlécben hordozzák a kép szerepét, a nullától számozott presentation frame indexet és az I/P/B kategóriát; időbeli transzformáció esetén a source fejléc `MATCHED TO` megfogalmazása nem állít nem létező bitstream-képtípust. Minden fájl SHA-256 hash-t kap; ImgBB, Catbox vagy Freeimage után a közvetlen URL-ről letöltött byte-ok hashének is egyeznie kell. Automatikus módban a szolgáltató csak az első sikeres kép előtt váltható, kézi módban egyáltalán nem; utána az egész csomagra rögzül, ezért egy BBCode soha nem kever hostokat. A feltöltési POST és az ellenőrző GET nem követ redirectet, a közvetlen URL szolgáltatói allowlisthez kötött. Az SSIM és PSNR a natív YUV/Y4M síkokon, páronként és összesítve készül; az annotált PNG-k RGB-konverziója ezért nem módosítja a metrikát. A hard gate páronként `SSIM >= 0.93` és `PSNR >= 35 dB`, összesítve `SSIM >= 0.95` és `PSNR >= 38 dB`; a B-frame SSIM-átlaga legfeljebb 0.03-mal maradhat el a P-frame átlagtól. Ezen felül minden pár rögzíti a síkonkénti előjeles átlageltérést (encode mínusz reference, 8 bites kódértékben, ugyanabból a natív Y4M mintából), és a minták átlaga síkonként legfeljebb 1,5 kódérték lehet: egy rendszeres szín- vagy szintkülönbség (hibás mátrix, tartomány vagy transzfer a kódolócsőben) a PSNR-t nem feltétlenül viszi a küszöb alá, az átlageltolódást viszont megmutatja. Olvashatatlan mintát a kapu figyelmen kívül hagy. A comparison nem futtat teljes filmes VMAF-, SSIM- vagy PSNR-menetet, így a költsége a rövid probe-ablakokra és a kiválasztott képpárokra korlátozott. A teljes videó-comparison hard időkerete 1800 másodperc; a worker ezt túllépve review állapotot kér ahelyett, hogy korlátlan elemzést folytatna. A korábbi `comparison_frames_per_type` mező csak konfigurációbetöltési kompatibilitásból marad meg, az új algoritmus nem használja. Az UPLOADING trust boundary minden mux-, audio- és comparison-fájlt újrahash-el a producer checkpoint ellen; csak manifestben pontosan rögzített bizonyíték publikálható.

A kész MKV külön hard gate-en igazolja az elvárt H.264/H.265 profilt, méretet, pixel-formátumot és a scanből átvett színmetaadatot. HDR10-nél az első dekódolt képkockák Mastering Display és MaxCLL/MaxFALL oldalsó adatai is pontosan egyeznek; Dolby Vision és dinamikus HDR10+ adat alapértelmezetten tiltott. Ha a job explicit `video.dynamic_hdr` megtartást kért, a kapu csak a tervezett réteget engedi, és annak meglétét kötelezően bizonyítja (lásd „Minőségi szakaszok”). Eltérő kézi színcímke explicit színkonverzió nélkül nem engedélyezett.

## Minőségi szakaszok

A `pipeline-prepare` szakasz három opcionális, checkpointolt lépéssel bővül. Mindhárom alapértelmezetten kikapcsolt; kikapcsolva a kódoló parancssora és a kapcsolódó szakaszok nem változnak. Az effektív beállítások egyetlen új, 0 alapértékű `noise_reduction` kulccsal bővülnek.

```text
reference remux → integritás → crop-policy (+ aspect_profile) → script → terv
                                                                   ├─ dynamic-hdr   (video.dynamic_hdr ≠ discard)
                                                                   └─ crf-search    (video.auto_crf.enabled)
```

**Automatikus CRF (`crf_search.py`).** A `vspipe --info` képkockaszámából determinisztikus, egymást nem átfedő mintaablakokat tervez, és ezekből ugyanazon referenciagráf végén (`std.Splice`) mintaszkriptet renderel, ezért a próbák pontosan azt a képet kapják, mint a végleges kódolás. A keresés bracketing/interpolációs algoritmus negyed-CRF lépéssel; a legmagasabb olyan CRF-et választja, amely a célpontszámot még eléri, és sosem választ elbukott próbát. A próbák külön stage-markerek (`crf-probe-<crf>.json`), a jelentés (`analysis/crf-search.json`) a `selection_sha256`-hoz kötött, és a `pipeline-prepare` marker kimenetei között szerepel. Az effektív CRF a `_load_prepared_scan_and_selection` betöltőn át jut el minden későbbi szakaszhoz és a manifestbe. Elérhetetlen célnál `NEEDS_REVIEW` (`crf_target_unreachable`) a válasz.

**Dinamikus HDR (`hdr_dynamic.py`).** A `resolve_dynamic_hdr` tiszta függvény dönt: x265 HDR10 kimenet, progresszív időzítés és a forrás ténylegesen hordozott metaadata kell hozzá. A worker a referencia HEVC-folyamát `hdr10plus_tool extract`, illetve `dovi_tool extract-rpu` csővezetékbe tolja, az eredményt validálja (HDR10+ JSON `SceneInfo`; Dolby Vision `info --summary` profil és képkockaszám), és **pontosan** összeveti a kódolt idővonal képkockaszámával. A fájl SHA-256-ja a stage inputjának része. A kódolás az `-x265-params` értékébe futásidőben illeszti a metaadat útvonalát (`dhdr10-info`, illetve `dolby-vision-profile`/`dolby-vision-rpu`); ezek sosem kerülnek a tartósított beállításokba. Mivel a libx265 burkoló ismeretlen paraméternél csak figyelmeztet, a képességet a `x265 --help` alapján előre ellenőrizzük, a kész MKV-t pedig a QC független bizonyítja: HDR10+-nál `SMPTE2094-40` side data, Dolby Visionnél `DOVI configuration record` (profil 8, `bl_signal_compatibility_id` 1, RPU jelen).

**Képarányprofil (`qc/crop.py`).** A teljes filmes `cropdetect reset=0` napló futó burkolója csak nőhet, ezért a burkoló tényleges lépcsői (a bevezető percek után, legalább 8 képpont változással) egy változó képarányú jelenet első képkockáját jelölik. A profil a `crop-policy.json` része és `worker.variable-aspect` esemény. Ha a napló legfeljebb három ilyen lépcsőből áll, és a legszélesebb vásznat legalább 240 megfigyelés támasztja alá, a korábban `unstable_detection` miatt blokkolt film a legszélesebb vászonnal halad tovább: ez konstrukció szerint nem vág le képet.

**Zaj- és szemcseprofilok.** A `noise_reduction` a kódoló saját transzformtartománybeli zajcsökkentése (x264 `nr`, x265 `nr-intra`/`nr-inter`). Nem előszűrő: a referencia érintetlen marad, így az SSIM/PSNR/VMAF-kapuk a kodek hűségét mérik. A névre szóló csomagok (`media/noise_profiles.py`) konkrét beállításértékekre bomlanak, ezért a manifest és az FFmpeg parancs mindig a ténylegesen használt számokat írja le.

## Adatbázis: migráció, mentés, visszaállítás

A séma-előrelépés egy rendezett regiszter (`db.MIGRATIONS`): a `MIGRATIONS[n]` az `n` sémát `n + 1`-re emeli az inicializációs tranzakcióban. Jelenleg egy lépés van (v1 → v2, a pause/cancel oszlopok). Egy jövőbeli verzió csak egy új bejegyzést és az idempotens blokkban lévő táblákat igényel; indulásnál a rendszer először mentést készít, aztán sorban végrehajtja a hiányzó lépéseket, és rögzíti őket a `schema_migrations` táblában (`from_version`, `to_version`, `kind`, `applied_at`, `backup_name`, `app_version`). A tábla az idempotens v2 blokk része, ezért a `schema_version` értéke és az installer sémaellenőrzései változatlanok. Ismeretlen sémaverzió továbbra is fail-closed.

A `db_backup` modul az SQLite online backup API-t használja, nem a `.sqlite3`/`-wal`/`-shm` fájlok másolását. A másolat konzisztens pillanatkép (a véglegesített WAL-oldalakkal), `journal_mode=DELETE` miatt egyetlen önálló fájl, és csak `PRAGMA integrity_check` után, atomi átnevezéssel kap végleges nevet (`encoder-<UTC>-<címke>-<token>.sqlite3`); mellé kerül a manifest (méret, SHA-256, séma, munkák száma). A megőrzés címkecsoportonként számít (`scheduled` 14, `manual` 10, `pre-migration` 5, `pre-restore` 3; a `-v<N>` végződés egy csoportot alkot).

A migráció előtti mentés a migrációs tranzakcióban, az írási zár birtokában készül, így konzisztens. Hibája csak naplózódik: a migráció egyetlen atomi tranzakció, és az installer önállóan is pillanatképet készít az `init-db` előtt. Az ütemezett mentést a worker üresjárati ciklusa végzi (legfeljebb 10 percenként ellenőrzi, hogy esedékes-e). A visszaállítás offline művelet: a mentést ellenőrzi, a jelenlegi adatbázisról `pre-restore` mentést készít, törli a `-wal`/`-shm` fájlokat és atomi cserével írja vissza; foglalt pipeline mellett megtagadja (`--force` felülírja).

## Statisztika, profilkönyvtár és lejátszó

A `job_statistics` tiszta függvényekből áll; a bemenete a job sora, az eseménynapló, az artifaktumok és a job gyökerében megmaradó bizonyítékfájlok. A kódolási idő az eseménynapló `job.state` átmeneteiből jön (minden `ENCODING` szakasz), a `job.control.paused`/`resumed` párok átfedése levonva. A forrásméret az egyetlen adat, amelyet a worker kifejezetten erre rögzít (`analysis/source-size.json`, best effort, sosem buktathat el kész kódolást).

A `profile_library` fájlalapú (`<state>/profile-library/<id>.json`, atomi írás). Az azonosító a névből származik, ezért egy megosztott fájl nem választhat útvonalat; minden bejegyzés valódi `EncoderSettings` felépítésén megy át, és a lemezhez kötött mezők kizártak. Egy sérült vagy kézzel szerkesztett fájl nem rejti el a többit.

A `previews` szolgáltatás `ffprobe`-bal olvassa az MKV-t, `ffmpeg`-gel készít H.264/AAC kivonatot (`-ss` a bemenet előtt a gyors keresésért, HDR-nél zscale/tonemap lánc), shell nélkül, kemény időkorláttal és globális zárral (egyszerre egy). A gyorsítótár-kulcs az MKV nevéből, méretéből, módosítási idejéből és a kérésből képződik; a jobonkénti (12 db) és összesített (2 GiB) korlát a legrégebbit törli. A kivonatok a `cache` gyökér alatt vannak, sosem a completed fában.

## Külső források

A `bdencode.external` csomag más forrás hangját és SRT-feliratát illeszti a cím képéhez. Felhasználói leírás: [EXTERNAL_SOURCES.md](EXTERNAL_SOURCES.md).

- `frame_map`: 64×36-os szürke lenyomatokból képkockánkénti eltolást számol (vágásritmus, geometria, legjobb út, egyetlen vágásként megoldott törések). A hangot szándékosan nem használja időreferenciának.
- `render`: racionális arányú nyújtás, majd a darabok lerakása minta szerint. Az AC-3 kódoló 256 mintás késését az elejéről levágja, így nem kell konténer-késleltetés.
- `subtitles`, `source`, `spec`, `verify`: SRT-átidőzítés, a forrás megnyitása (fájl, DVD-mappa, képfájl), a selection szerződése, és a kész fájl ablakonkénti mérése.

A nehéz lépések `python -m bdencode.external` alfolyamatként futnak. A térkép SHA-256-ja a jóváhagyás tárgya; a selection-kivonatok (`_selection_hash`, `_preparation_inputs`) kihagyják az `external_sources` mezőt, ezért a jóváhagyás nem futtatja újra a cím saját szakaszait.

A cím saját mux és QC szakasza változatlan: a külső sávok a QC végén, egy második mkvmerge-lépésben kerülnek be (`_merge_external_tracks`). Az első mux `work/output.base.mkv` néven megmarad, és újrafuttatáskor a `_restore_base_mux` visszaállítja, így a korábbi ellenőrzések érvényesek maradnak. A `mode: "fit"` ugyanezt használja kódolás nélkül; a saját sávok kiválasztását a stream-hash bizonyítja.

## Tesztelés és CI

A telepítő argumentumútjait a `tests/test_windows_install_powershell.py` a valódi `windows.ps1`-ből AST-tel kivágott kóddal futtatja (paraméterblokk, 8796-os port védelme, továbbító függvények, emelt jogú újraindítás, RunOnce-regisztráció), csak a rendszert érintő parancsokat cserélve felvevőre. Minden telepített shellben lefut (PowerShell 7 és Windowson a Windows PowerShell 5.1), és a második lépésben a shell saját parancssor-értelmezőjével köti vissza a továbbított sort. A CI ugyanezt Linuxon (Python 3.11–3.13) és Windowson futtatja.

## Audio evidence

Minden választott sávhoz sample rate/count, start delay, duration, bit depth, channels/layout, EBU R128, peak/clipping, astats és phase mérés készül. A source és a végső MKV sávjának spektruma azonos FFmpeg scale/window/pixel formátummal külön PNG. Copy és FLAC esetén a kanonikus dekódolt `pcm_s32le` SHA-256, a topológia és legfeljebb egy audio-sample PTS-tolerancia kötelező gate.

Nem-COPY audiónál egy teljes, countolt decoded-frame menet külön mintakurzort épít a `PTS`, `nb_samples`, `sample_rate` és stream time-base adatokból. Minden egymást követő frame-nél tiltott a time-base tolerancián túli gap/overlap; a source → sidecar és source → final összmintaszámának és normalizált végpontjának a kodekpolicy toleranciáján belül kell maradnia. A nyers frame-JSON privát, ideiglenes checkpoint-evidence; a publikus audio manifest csak a kompakt verdictet tartalmazza.

AC-3/E-AC-3/DTS veszteséges átkódolásnál a PCM hash szándékosan nem fut és nem jelenik meg hibaként. Helyette az effektív cél-codec, bitráta, 48 kHz mintavétel, tervezett csatornaszám, kezdő PTS és legfeljebb egy codec-frame időtartam-eltérés a hard gate. A manifest `verification_mode` és `effective_target` mezőkkel rögzíti, melyik szabály érvényesült.

FLAC esetén a tömörítési szint 8, a dekódolt PCM-egyezés kötelező. TrueHD Atmos/DTS:X objektum-metaadat FLAC-ban nem tartható meg; ehhez a frontend Copy-t ajánl és figyelmeztet.

Az AC-3 preset 640 kb/s, az E-AC-3 1024 kb/s, a DTS core 1536 kb/s; mindegyik 48 kHz-es és legfeljebb 5.1 csatornás. A 6.1/7.1 forrás downmixe látható figyelmeztetés és naplózott effektív cél mellett történik. DTS-HD MA/HRA vagy DTS:X forrás `dts` céljánál a worker a beágyazott DTS core-t `dca_core` bitstream-szűrővel, újrakódolás nélkül emeli ki; sima DTS-t másol, TrueHD/egyéb forrást a `dca` encoderrel kódol.

A Blu-ray LPCM (`pcm_bluray`) nem muxolható változtatás nélküli bitstreamként Matroskába, ezért ennél a sávnál a backend elutasítja a Copy választást, és FLAC/AC-3/E-AC-3/DTS vagy omit döntést kér. A FLAC út továbbra is sample-pontos PCM-hash gate-en megy át.

## Artifact policy

A publikus MKV nem tartalmaz csatolmányt vagy `BDENCODE_JOB`/`SETTINGS` globális taget. A `completed/<release>/` mappába az MKV, a comparison vizuális bizonyítékai/metrikái/BBCode-ja, az audió comparison és a spektrumképek kerülnek. A 2-es sémájú `.bdencode-owner.json` csak a kimeneti nevet és az MKV SHA-256 hashét tartalmazza.

A raw és sanitizált log, manifest, MediaInfo/MKVInfo, forráselemzés, parancsargumentum, gépútvonal, job UUID és teljes beállítás a privát job-munkatérben és az adatbázis artifact-tárában marad. Minden job privát manifestje továbbra is rögzíti a bináris verziókat és SHA-256 hasheket, OS/CPU adatot, source fingerprintet, effektív profilt, filter script hashét és artifact hasheket.

A release-csomag egy harmadik, szintén privát tárolási tartomány. Nem része sem az MKV-nak, sem a publikus completed sidecaroknak, és jobtörléskor a publikus release megőrzése mellett külön eltávolítható. A release-preparation API csak logikai payloadútvonalat és receipt-eket ad vissza; belső kit- vagy completed fájlrendszerútvonalat nem.

## Schema v2 migration

A 2.1 SQLite `schema_version = 2` sémát használ. A megnyitási folyamat kizárólag az 1-es és 2-es verziót fogadja el. V1 esetén egy `BEGIN IMMEDIATE` tranzakció hozzáadja a `control_state`, `control_revision`, `control_requested_at` és `control_message` oszlopokat, majd 2-re emeli a metadata verziót. Az új mezők alapértéke `RUNNING` és `1`, így a meglévő jobok megőrzik pipeline-állapotukat és futtathatók maradnak.

Az ezt követő idempotens v2 schema blokk újraépíti a pause-t figyelembe vevő queue/lane indexeket, és létrehozza a `release_preparations`, valamint `release_preparation_events` táblákat. SQLite WAL és `synchronous=FULL` marad érvényben. Ismeretlen vagy jövőbeli sémát a backend fail-closed módon megtagad; downgrade write nincs támogatva.

## Updates

A napi timer (`bdencode-update.timer`) a `bdencode-update.service` oneshotot indítja, amely a `bdencode-release-update` segédet futtatja (`install/release_update.py`). A segéd csak új kiadást keres: a beállított repository (`/etc/bdencode/release-update.toml`) legmagasabb stabil `vX.Y.Z` tagjét hasonlítja a telepített verzióhoz. Csak újabb tagnál, bizonyítottan telepítésbiztos queue mellett és jelszó nélküli `sudo` birtokában tölti le a taget. Ellenőrzi, hogy a tag és a `pyproject.toml` verziója egyezik, és hogy a telepítő meg a prebuilt frontend megvan, majd a kiadás saját telepítőjét futtatja a telepítő felhasználóként (`install/install.sh`, Windows/WSL alatt `install/wsl-install.sh`). A telepítő tranzakciós snapshotja, schema-safe rollbackje és egészségellenőrzése változatlanul védi a frissítést; a segéd csak a döntést és a naplózást végzi (`/var/lib/bdencode/release-update/status.json` és `release-update.log`). `BDENCODE_UNATTENDED_UPDATE=1` mellett a telepítő nem állítja le a `bdencode-update.service` unitot, mert ő maga abban fut. Egy kiadást, amelynek telepítése kétszer meghiúsult, a segéd addig nem próbál újra, amíg újabb tag nem jelenik meg. A segéd gyökérként fut, de a hálózati műveleteket (`git ls-remote`, `git clone`) a telepítő felhasználóként, tisztított környezetben és `GIT_ALLOW_PROTOCOL` korláttal végzi; a repository-cím csak jelszó nélküli `https://` (helyi tükörnél `file:///`) lehet. A nem root-tulajdonú vagy csoport/mások által írható `release-update.toml` hibával megállítja a futást.

Opcionális kiadási aláírás (`require_signed_tags = true`): a letöltött annotált tag SSH-aláírását a root-tulajdonú `signers_file` (`allowed_signers`, névtér `git`) kulcsaival ellenőrzi a `git verify-tag` (`gpg.ssh.program=ssh-keygen`), és megköveteli, hogy a tag a letöltött commitra mutasson. Az aláíratlan, ismeretlen kulccsal aláírt vagy könnyű (lightweight) tag `invalid_release`, azonnal blokkolt állapotot kap, és a telepítő el sem indul; hiányzó vagy üres bizalmi lista, illetve hiányzó `ssh-keygen` `check_failed`, tehát az ellenőrzés soha nem kapcsol ki csendben. Az ellenőrzés a kiadási lánc megsértése (repository-fiók, átvitel) ellen véd. A telepítő fiókjának megszerzése ellen nem, mert az a klónt és saját git-konfigurációját is kezeli. Csak a kézi `install --tag … --allow-unsigned` hagyhatja ki, például egy aláírás előtti kiadás visszaállításához.

Az alábbi APT- és tool-tranzakció a médiaeszköz-frissítőre (`bdencode-daily-update`) vonatkozik. Ezt a timer már nem indítja, de kézzel futtatható, a félbemaradt korábbi frissítések helyreállítása pedig változatlanul ezt a gépezetet használja.

Az APT-tranzakció a hash-ellenőrzött csomagokat a tranzakció privát, root-only archívum-gyorsítótárába (`apply-cache`) másolja az apt által várt fájlnévvel, és `név=verzió` formában telepíti őket `--no-download` mellett. Helyi `.deb` útvonal megadása nem működne: ha a fájl verziója megegyezik a tároló jelöltjével, az apt eldobja, és a tárolóból akarná letölteni (2.4.0 előtt ezen bukott el minden futás). A gyorsítótárból az apt továbbra is a Packages index hash-ével ellenőrzi a fájlt, és a `DPkg::Pre-Install-Pkgs` guard csak a manifestben szereplő hashű, a tranzakció saját könyvtáraiban lévő archívumot engedi át.

A médiaeszköz-frissítő közös deployment lockkal előbb lezárja az új job-claim lehetőségét, és csak bizonyítottan idle queue esetén állítja le az API/worker szolgáltatást. Az APT-indexelés külön, Debian main/bookworm/bookworm-updates/bookworm-security forráslistát használ; proposed-updates, backports és third-party repository nem kerülhet a médiacsomag-tervbe. A kezelt source-csomagokat globális negatív pin védi, ezért unattended-upgrades, általános `apt upgrade` vagy más rutin APT-frissítés sem válthatja le a verziójukat; csak a tranzakció izolált preferences-scope-ja kerüli meg ezt a pint. A root által szándékosan kért eltávolítás nem tartozik e garancia körébe.

Módosítás előtt tartós, root-only tranzakció készül `/var/lib/bdencode/apt-transactions` alatt. A szimulált terv minden csomagjának új `.deb` fájlja előre letöltődik, a telepített régi példány pedig `dpkg-repack` vaultba kerül. Package/version/architecture/source/SHA-256 eltérés, új telepítés, eltávolítás, held vagy Essential/Protected csomag fail-closed eredmény. Az APT v3 pre-install hook közvetlenül a `dpkg` előtt ismét összeveti a valós action listát a manifesttel, és `--no-download --no-remove` mellett csak a rögzített helyi fájlokat engedi át.

Az APT állapotgép `PREPARED → APPLYING → APPLIED → VALIDATING → COMMITTED`; minden nem végleges, már mutáló állapot `ROLLING_BACK → ROLLED_BACK` ágon áll vissza. Minden vault-fájl, állapot és active marker fájl+könyvtár `fsync` után, atomi cserével kerül lemezre. Egy második runtime journal még a módosítások előtt rögzíti a régi és a candidate tool-release-t, az API/worker, valamint az APT-timerek előző állapotát. Emiatt a csomagcommit és a tool-symlink aktiválása közötti megszakítás sem hozhat létre hibrid runtime-ot.

SIGKILL esetén az updater `ExecStopPost`, reboot után pedig a szolgáltatások és az `apt-daily` előtt futó recovery unit veszi fel a deployment lockot. Runtime/APT journal esetén előbb leállítja az APT-timereket és kivárja a már futó APT/dpkg oneshot természetes végét; APT-only crash esetén még ez előtt tartósan szintetizálja a hiányzó runtime pre-state-et. Ezután leállítja az esetleg futó runtime-ot, visszaállítja a symlinket és az összes régi `.deb` fájlt, ellenőrzi a pontos verziókat, az APT/dpkg konzisztenciát és a doctort, majd csak sikeres helyreállítás után engedi az API/worker indulását. Sikertelen rollback `RECOVERY_REQUIRED` állapotban blokkolva hagyja őket.

Az `apt-daily.service` és az `apt-daily-upgrade.service` külön systemd dependency drop-int kap: mindkettő csak sikeres BDEncode recovery után indulhat. Ezért egy félbemaradt `dpkg`-helyreállítás alatt az általános automatikus APT sem módosíthatja tovább a csomagállapotot.

A külön verziózott VapourSynth tool-release és a benne fordított natív libbluray scanner a csomagtranzakcióval együtt validálódik. Plugin/VMAF/valós x264+x265 codec-smoke/doctor teszt előzi meg az atomi symlink-aktiválást. A commit csak API healthcheck és a worker DB-/lock-inicializálása után kiküldött systemd `READY=1` jelzés után történik; hiba esetén előbb a régi symlink, majd a régi APT stack áll vissza, és azon is lefut a doctor. Folyamatban lévő job alatt nincs megszakítás vagy hot swap.

Az installer a saját mutációi előtt fix célpontlistás, tartós snapshotot publikál `/var/lib/bdencode/install-transactions` alatt. Ez lefedi az app/tool pointereket, a változó systemd unitokat, az updater scripteket (`bdencode-release-update`, `bdencode-daily-update`), az APT source/pin/drop-in fájlokat, a telepítő által kezelt `credential.conf` drop-int, a configot és az nginx route-ot; az üzemeltetői `tracker-local.conf` szándékosan kívül marad. A tranzakció külön megőrzi mindkét natív APT-timer aktív és engedélyezett állapotát is.

A schema-migráció külön adatbiztonsági határ. Miután az API és a worker leállt, de még a candidate `init-db` előtt, az installer a SQLite backup API-val konzisztens, root-only mentést készít a live adatbázisról, digesttel és a tranzakció állapotával kötve. Nem nyers `.sqlite3`/`-wal`/`-shm` fájlmásolásra támaszkodik: a backupba a commitolt WAL-oldalak is bekerülnek. Candidate-hiba vagy a tartós `HEALTHY` döntés előtti crash rollbackjénél a szolgáltatások leállított állapotában először ez az egységes mentés áll vissza és a candidate után maradt WAL/SHM sidecarok eltűnnek, majd az integritás- és sémaellenőrzés után következnek az előző app pointerek és konfigurációs célpontok; csak ezután indíthatók a régi szolgáltatások. Hiányzó, hibás digestű vagy nem schema-safe mentés `RECOVERY_REQUIRED` állapotot és blokkolt runtime-ot eredményez, így egy v1-et váró 2.0 backend soha nem indulhat véletlenül v2 adatbázissal. Tartós `HEALTHY` után a recovery már a validált candidate commitját finalizálja, és nem áll vissza a régi sémára.

Az `apt-get` előtt a timerek leállnak, a már futó APT/dpkg oneshot természetesen kifut, és a media pin már a csomagművelet előtt aktív. Az installer minden `apt-get` gyermekét külön `/run/lock/bdencode-installer-apt.lock` alatt futtatja. Recoverykor előbb ez, majd a natív frontend/backend/cache/list lockok szabadulását kell kivárni; félbemaradt konfiguráció javítási kísérlete után a runtime csak üres `dpkg --audit` és sikeres `apt-get check` mellett indulhat. A recovery helperk, a stabil API/worker recovery drop-inek és az install-watchdog a rollbacken kívül maradnak. Az `OBSERVING` fázisban csak az API és a rögzített timerek állhatnak le a queue/APT ellenőrzéséhez, ezért busy queue vagy ekkori crash nem szakítja meg a workert; a teljes célpont-rollback csak a tartós `PREPARED` döntés után engedélyezett. A fájlok és szükség esetén a schema-kompatibilis adatbázis visszaállítása, illetve a validált candidate commitja után külön `services-pending` marker marad addig, amíg a kívánt service-startok sorba nem kerültek. Normál hiba ugyanazt az idempotens állapotgépet futtatja, SIGKILL után pedig a négy install/runtime/APT markert figyelő `bdencode-install-recovery.path` azonnal, rebootkor a recovery gate folytatja.

A kézi installer futó `SCANNING`, `UPLOADING`, számítási szakasz vagy
`NEEDS_REVIEW` alatt nem aktivál új kiadást. A `QUEUED`, `AWAITING_SELECTION` és
még el nem indított `READY` munkák tartósan telepítésbiztosak; a deployment lock
megakadályozza, hogy az ellenőrzés és az aktiválás között valamelyik worker-sáv
új munkát foglaljon. `UPLOAD_FAILED` után az új worker ugyanabból az atomi
checkpointból csak a feltöltési szakaszt folytathatja.
