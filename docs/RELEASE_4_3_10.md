# Accofil BDEncode 4.3.10 kiadási jegyzet

Javítás: a referencia-remux nem tartja a memóriában a film első fél óráját, ha a lemezen ritka („forced”) felirat van. A lemez helyi másolata sem marad el egy pillanatnyi memóriahiány miatt.

## Referencia-remux

A remux addig nem írt lemezre, amíg minden sávból nem érkezett adat. A Runner (2026) UHD lemezén az egyik forced felirat első sora a 29. percben jön, ezért addig minden, körülbelül 13 GB, a memóriában gyűlt. Egy még később kezdődő felirat a gép teljes memóriáját elfogyaszthatta volna. Most legfeljebb 10 másodpercnyi anyag várakozik.

A sávok tartalma és időzítése nem változik. A korábban elkészült referenciák érvényesek maradnak.

## A lemez helyi másolata

Windowson a program a lemezt először a saját meghajtójára másolja, mert onnan sokkal gyorsabban olvas. Gyors másolás közben a Windows-mappa olvasása néha egy pillanatra memóriahiányt jelez („Cannot allocate memory”). Eddig ez a másolás végét jelentette, és a remux a lassú úton olvasott. Most a program rövid várakozás után megismétli az olvasást.

A beállítások nem változnak.
