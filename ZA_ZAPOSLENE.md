# Kako da okačite post za artikal (uputstvo za zaposlene)

Post i Story se objavljuju na Instagramu (i Facebook stranici) G Store-a, u našem standardnom dizajnu. Ne treba Vam nikakva lozinka od Instagrama, samo GitHub nalog.

---

## Jednom, na početku (5 minuta)

1. Napravite besplatan nalog na **https://github.com/signup** (poslovni ili lični email).
2. Pošaljite svoje GitHub korisničko ime vlasniku.
3. Stići će Vam email **„invited you to collaborate on gstoreweb/instagram“** → kliknite **View invitation** → **Accept invitation**.

---

## Svaki put kad hoćete post

### 1. Otvorite stranicu za objavu
**https://github.com/gstoreweb/instagram/actions/workflows/instagram.yml**

Desno kliknite zeleno dugme **Run workflow**. Otvoriće se mali formular.

### 2. Popunite formular

| Polje | Šta upisati | Primer |
|---|---|---|
| **Način rada** | Prvo **proba**, posle **objavi odmah** | proba (ništa ne objavljuje) |
| **Link proizvoda** | Link artikla sa gstore.rs (obavezno) | https://www.gstore.rs/artikal/dron-dji-mini-4-pro--rcn2 |
| **Oznaka na slici** | Kratak natpis gore desno (opciono) | PONUDA DO 31.12. |
| **Cena** | Cena na slici, samo broj (opciono, inače cena sa sajta) | 84990 |
| **Stara cena** | Precrtana cena (opciono) | 95822 |
| **Opis** | Vaš tekst umesto opisa sa sajta (opciono) | |
| **Dodatak** | Rečenica ispod opisa (opciono) | Besplatna dostava do kraja meseca! |

Sve opciono možete ostaviti prazno. Ove izmene važe **samo za taj jedan post**.

### 3. Prvo proba
Ostavite **proba (ništa ne objavljuje)** i kliknite zeleno **Run workflow**.

- Posle 1–2 minuta pojavi se red sa **zelenom kvačicom** ✅.
- Kliknite na njega → skrolujte dole do **Artifacts** → **slike** → preuzmite i pogledajte post i Story.

### 4. Objava
Ako slike izgledaju dobro: ponovo **Run workflow**, isti podaci, ali izaberite **objavi odmah**.

- ✅ zelena kvačica = post i Story su na Instagramu (i Facebook-u).
- ❌ crveni X = nešto nije uspelo. Kliknite na njega → **post** → **Objava** i pošaljite sliku ekrana crvenih redova vlasniku.

---

## Pravila
- Uvek prvo **proba**, pa tek onda **objavi odmah**.
- Ne menjajte fajlove u repozitorijumu (kod, config) – samo koristite **Run workflow**.
- Ne objavljujte isti artikal dva puta zaredom.

---

## Za vlasnika: kako dodati zaposlenog

1. Otvorite **https://github.com/gstoreweb/instagram/settings/access**
2. Kliknite **Add people**, upišite GitHub ime zaposlenog → **Add to repository**.
3. Da uklonite nekoga: ista stranica → pored imena **Remove**.

Napomena: zaposleni ne vide token (stoji u Secrets), ali kao saradnici mogu da menjaju fajlove u repozitorijumu. Dodajte samo ljude od poverenja.
