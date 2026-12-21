# Accofil BDEncode 4.3.15 kiadási jegyzet

- **TrueHD az utolsó ellenőrzésnél:** ha a kész fájl hangsávjában egy köztes csomagnak nincs időbélyege, a munka nem áll meg „audio duration evidence is incomplete” hibával. A sáv elején vagy végén hiányzó időbélyeg továbbra is hiba.
- **Csomag-idővonal:** ugyanez a köztes hiány a hangsávok idővonalának összevetését sem buktatja el.
- **Több darabból álló filmek és B-képkocka nélküli források** összehasonlítása javítva.
- **UHD lemezek:** a leképezetlen, „Unknown: none” adatfolyam hibaüzenetei nem számítanak forráshibának.
- **VC-1 források:** az ellenőrzés nem fut időtúllépésbe.
- A lemezelemzés nem vesz fel fölös, nyelv nélküli M2TS klipet, ha talált playlistet.
