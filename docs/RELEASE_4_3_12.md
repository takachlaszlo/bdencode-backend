# Accofil BDEncode 4.3.12 kiadási jegyzet

Javítások: idegen weboldal nem küldhet parancsot a programnak, jó szög a többszögű lemezeken, újraindítás hibás vágás után, feliratnyelv, és négy hiba a varázslóban.

## Idegen weboldalak kérései

A program eddig is elutasította volna azokat a módosító kéréseket, amelyeket egy másik weboldal indít a böngészőből. Az ellenőrzés viszont a cím elejét nézte, és a `/encoder` előtag miatt egyetlen kérésre sem illett. Most minden módosító kérésre érvényes. A saját felület és a böngésző nélküli kliensek ugyanúgy működnek, mint eddig.

## Többszögű lemezek

A program 1-től számozza a szögeket, az FFmpeg 0-tól. Ezért az 1. szög kiválasztásakor a lemez 2. szöge került a kódolásba. Most a kiválasztott szög kerül bele. Az egyszögű lemezeket ez nem érintette.

## Újraindítás hibás vágás után

Ha a teljes ellenőrzés szerint az automatikus vágás levágna a képből, a munka megáll, és újraindítást kér. Az újraindított munka eddig ugyanott megállt, mert a régi előkészítést érvényesnek vette. Most újra előkészíti a filmet, minden képkockát megnéz, és a teljes képet megtartja.

## A felirat nyelve

Egy cirill betűs felirat egyetlen „ok” szótól 99%-os biztonsággal angolnak számított. Most legalább három ismert szó és a szavak 5%-a kell a döntéshez; ennél kevesebbnél a nyelv ismeretlen marad, és neked kell megadnod.

## Varázsló

- A sávnévbe szóköz is írható.
- A 16 bites FLAC-ra állított sáv megmarad, ha a munkát újra megnyitod vagy ugyanazokkal a beállításokkal töltöd be.
- Újratöltéskor a külső hang- és feliratforrások is megmaradnak. Az illesztésüket az új munkában újra jóvá kell hagyni.
- Egy külső forrás törlése után felvett új forrás nem írja felül a megmaradtat.
