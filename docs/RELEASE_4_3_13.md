# Accofil BDEncode 4.3.13 kiadási jegyzet

Javítások: elcsúszó hang és felirat a rövid darabbal kezdődő lemezeken, a TrueHD-sávok memóriaigénye, újramuxolás külső sávok után, NTSC DVD hangja, és továbblépés egy bizonytalan feltöltés után.

## Elcsúszó hang és felirat

Néhány lemezen a film több darabból áll, és a darabok órája a találkozásnál ugrik. Az FFmpeg a 10 másodpercnél kisebb ugrást szünetnek vette, és lyukat hagyott a köztes fájlban. A kész képből a lyuk eltűnt, a hangból és a feliratból nem, ezért onnantól a film végéig késtek. A Svengali (2013) lemezén ez 33,9 másodperctől 7,9 másodperc volt.

- A program most a lemez darabjaiból számolja ki, mekkora ugrást kell kiigazítani. A többi lemez köztes fájlja ugyanúgy készül, mint eddig.
- A kódolás előtt összeveti a köztes fájl hosszát a lemezével, és ha lyukat talál benne, megáll. Ugyanezt a kész fájl ellenőrzésekor is megteszi, így a korábbi verzióval előkészített munkák sem csúsznak át.
- A hibás köztes fájlt nem használja fel újra.

## TrueHD-sávok memóriaigénye

A hangsávok ellenőrzése a sáv összes csomagját egyszerre töltötte a memóriába. Ez egy kétórás film TrueHD-sávjánál kb. 10 GB volt. Most soronként olvassa a listát, és ugyanahhoz néhány száz MB elég. Az ellenőrzés eredménye nem változott.

## Újramuxolás külső sávok után

Ha egy külső hangsávval vagy felirattal már elkészült munkát más beállításokkal újra muxoltál, az ellenőrzés visszatette a régi fájlt az új helyére. Most az új mux előtt a régi másolat törlődik.

## NTSC DVD hangja

Az NTSC DVD mindig 29,97 képet ígér, de a film rajta általában 23,976 képpel van tárolva. A program emiatt 25%-kal lelassította az ilyen DVD-ről átvett hangot. Most a képeket a saját idejük szerint számolja. A PAL DVD-ket ez nem érinti.

## Bizonytalan feltöltés

Ha a tracker válasza nem volt egyértelmű, és a Dupe check megtalálta a feltöltést, a kiadásból nem volt tovább út. Most az azonos nevű találatnál az „Ez az én feltöltésem” gombbal jelölheted meg. A program újra nem tölt fel semmit, csak elindítja a seedet. Az Aither a saját torrentjét csak a feltöltés válaszában adja oda, ezért ott azt kézzel kell letölteni.
