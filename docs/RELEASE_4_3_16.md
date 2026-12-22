# Accofil BDEncode 4.3.16 kiadási jegyzet

- **Remux azon a gépen, ahol a felhasználó be van jelentkezve:** az eac3to (Wine) hibaüzenet nélkül leállt, a remux „bdencode-eac3to … exit code 1” hibával bukott el. A Wine a `/run/user` mappába akart írni, amit a worker csak olvashatónak látott. A worker elől ez a mappa mostantól rejtve van, a Wine az ideiglenes mappát használja. A hibás remux az „Újrapróbálás” gombbal indítható el.
