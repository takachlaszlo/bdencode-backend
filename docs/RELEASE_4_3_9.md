# Accofil BDEncode 4.3.9 kiadási jegyzet

Javítás: a sávelemzés nem olvassa végig a filmet, ha a lemezen ritka („forced”) felirat van. A feliratok nyelvét is jobban ismeri fel.

## A hiba

A sávelemzés hat, egyenként 30 másodperces mintát olvas. A minta olvasása addig tartott, amíg minden feliratsávban meg nem jött a minta utáni első felirat. Egy forced feliratsávban ez akár fél órával később van. A Runner (2026) UHD lemezén így egy minta 15 GB olvasásával 11 és fél percig tartott.

## A változás

- Az olvasás megáll, amint bármelyik sáv túljut a minta végén. Ugyanaz a minta így 6 másodperc, és ugyanazokat a feliratokat adja.
- Ez a lemezmappákra és a remux MKV-forrásokra is érvényes.
- A beállítások nem változnak.

## A felirat nyelvének felismerése

A program a PGS-felirat 0-s színét mindig átlátszónak vette. A Runner lemezén ez a betűk fehér kitöltése, ezért a szövegfelismerő csak a körvonalakat kapta meg, és a német feliratra magyar nyelvet javasolt. Most a lemez saját színtáblája dönti el, mi átlátszó.
