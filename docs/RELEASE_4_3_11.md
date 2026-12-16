# Accofil BDEncode 4.3.11 kiadási jegyzet

Javítás: ritka („forced”) feliratú lemeznél a film végén keletkező ártalmatlan üzenetek miatt nem áll meg a munka „sérült forrás” jelzéssel.

## A hiba

Ha a lemezen a hang tovább tart, mint a kép, a film végén levágott hangcsomagokról az FFmpeg „Packet corrupt” üzenetet ír. A program ezeket elengedi, ha a film vége szigorú ellenőrzéssel is hibátlanul dekódolható. Ehhez tudnia kell, hol tart a film, és ezt az FFmpeg időjelzőjéből olvasta ki. Ez az időjelző a leglassabb sávot követi. A Runner (2026) UHD lemezén a ritka forced felirat miatt a film végén is 1:30:48-at mutatott, ezért a program nyolc perccel a vége előtti sérülésnek vette az üzeneteket.

## A változás

A program a képkockák számából állapítja meg az üzenet helyét, ha a napló a teljes filmet tartalmazza. A film közben jelzett sérülés ugyanúgy megállítja a munkát, mint eddig.

A beállítások nem változnak. A megállított munka a frissítés után folytatható.
