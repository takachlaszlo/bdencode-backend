# Accofil BDEncode 4.3.17 kiadási jegyzet

- **Ál-adatfolyam a lemez végén:** ha az FFmpeg olvasás közben egy olyan adatfolyamot vél felfedezni, amely nincs a sávok között és nem kerül a filmbe (`probed stream N failed`, például a fájl utolsó bájtjaiban), a munka nem áll meg forráshiba miatt. A sávokat és a filmbe kerülő adatfolyamokat érintő hiba továbbra is megállítja. A megállt munka az „Újrapróbálás” után folytatódik.
