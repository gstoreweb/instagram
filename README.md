# Automatski Instagram postovi za gstore.rs — uputstvo

## Šta ovo radi

- Na svaka **2 dana** (oko 17h zimi / 18h leti) uzme jedan proizvod sa gstore.rs koji je **na stanju** i još nije objavljivan.
- Objavi **post** sa slikom proizvoda i tekstom: naziv, kratak opis, poziv da poruče na www.gstore.rs i hashtagovi. **Cena se ne prikazuje.**
- Odmah zatim objavi **Story** sa istom slikom i velikim natpisom **„NOVI POST – Pogledajte na našem profilu“**.
- Pamti sve objavljene proizvode u fajlu `objavljeno.json`, tako da se **nijedan proizvod ne ponavlja**.
- Ako želite da određeni proizvodi idu prvi, upišite njihove linkove u `izabrani_proizvodi.txt` (jedan po redu).
- Tekst objave, hashtagove i natpise na Story-ju menjate u `config.json`.

### Važno ograničenje (Instagram, ne naša skripta)

Instagram ne dozvoljava programima da urade „Podeli post u Story“ niti da dodaju klikabilan link ili stiker sa postom. Zato pravimo najbliže moguće: posebnu Story sliku sa istim proizvodom i natpisom „NOVI POST“. Ljudi koji je vide odu na profil i tamo je post na vrhu.

---

## Deo 1 — Instagram i Facebook (jednom, ~15 min)

**Preduslov:** Instagram nalog mora biti **Business** (ili Creator) i **povezan sa Facebook stranicom** G Store-a.
Provera: Instagram → Podešavanja → Tip naloga. Povezivanje: Facebook stranica → Podešavanja → Povezani nalozi → Instagram.

### 1. Napravite Meta aplikaciju
1. Otvorite **https://developers.facebook.com** i prijavite se istim Facebook nalogom koji upravlja stranicom.
2. Gore desno **My Apps → Create App**.
3. Ime: npr. `GStore Autopost` (Meta ne dozvoljava reči „Instagram“, „Insta“, „FB“ u imenu). Kada pita za namenu (use case), izaberite **Other**, pa tip **Business**.
4. Kad se aplikacija napravi, u levom meniju pronađite **Add product** i dodajte **Instagram** (opcija „API setup with Facebook login“).

Aplikacija može da ostane u „Development“ režimu — radi za Vaše sopstvene naloge.

### 2. Dobijte privremeni token
1. Otvorite **https://developers.facebook.com/tools/explorer**
2. Desno u polju **Meta App** izaberite aplikaciju `GStore Autopost`.
3. U **User or Page** izaberite **Get User Access Token**.
4. U **Permissions** dodajte ovih 6 dozvola:
   `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`, `business_management`
5. Kliknite **Generate Access Token**, u prozoru dozvolite pristup i **obavezno štiklirajte Vašu stranicu i Instagram nalog**.

### 3. Produžite token
1. Kopirajte dobijeni token, otvorite **https://developers.facebook.com/tools/debug/accesstoken**
2. Nalepite token → **Debug** → dole kliknite **Extend Access Token** → kopirajte novi (dugi) token.

### 4. Uzmite trajni token stranice i ID Instagram naloga
1. Vratite se u **Graph API Explorer**, nalepite dugi token u polje **Access Token**.
2. U polje za upit upišite `me/accounts` i kliknite **Submit**.
3. Kod Vaše stranice kopirajte:
   - `access_token` → ovo je **IG_ACCESS_TOKEN** (sačuvajte ga, ne delite ga ni sa kim)
   - `id` → ID stranice (treba u sledećem koraku)
4. Upišite upit `ID_STRANICE?fields=instagram_business_account` (umesto ID_STRANICE stavite broj iz koraka 3) → **Submit**.
5. Broj pod `instagram_business_account → id` je **IG_USER_ID**.

Provera: nalepite IG_ACCESS_TOKEN u Access Token Debugger — kod **Expires** treba da piše **Never**.

---

## Deo 2 — GitHub (jednom, ~10 min)

1. Na **https://github.com/new** napravite repozitorijum, npr. `instagram-gstore`, i izaberite **Public**.
   (Mora biti javan da bi Instagram mogao da preuzme sliku. U njemu nema lozinki — token ide u „Secrets“ koji niko ne vidi.)
2. U repozitorijumu kliknite **Add file → Upload files** i prevucite **sve fajlove i foldere** iz ovog paketa, uključujući folder `.github` (u njemu je raspored). Kliknite **Commit changes**.
   Ako se `.github` folder ne vidi u Windows-u: u File Explorer-u uključite **View → Hidden items**.
3. **Settings → Secrets and variables → Actions → New repository secret**, dodajte dva:
   - Ime `IG_USER_ID`, vrednost: broj iz koraka 4.5
   - Ime `IG_ACCESS_TOKEN`, vrednost: token iz koraka 4.3
4. **Settings → Actions → General → Workflow permissions** → izaberite **Read and write permissions** → **Save**.

### Probno pokretanje
1. Tab **Actions** → (ako pita, kliknite da omogućite) → levo **Instagram automatski post** → **Run workflow**.
2. Ostavite „proba (ništa ne objavljuje)“ → **Run workflow**. Kad završi (zeleno), otvorite ga i dole pod **Artifacts → slike** preuzmite i pogledajte kako izgledaju post i Story. Tekst objave vidite u koraku „Objava“.
3. Ako Vam se sviđa, ponovo **Run workflow** i izaberite **objavi odmah** — post i Story idu na Instagram.

Posle toga sve ide samo, na svaka 2 dana. Ako nešto ne uspe, GitHub Vam šalje mejl.

---

## Varijanta B — bez Facebook stranice (ako Deo 1 ne uspe)

Ovo koristite ako Vaš Facebook profil ne može da dobije pristup G Store stranici. Token se pravi direktno za Instagram nalog. Traje 60 dana, ali ga skripta sama obnavlja svaki dan.

1. U aplikaciji **GStore Autopost** levo: **Instagram → API setup with Unified login**.
2. U delu **Generate access tokens** kliknite **Add account** i prijavite se kao **g_store_webshop**. Dozvolite sve što traži.
3. Kliknite **Generate token** pored naloga i kopirajte token → to je **IG_ACCESS_TOKEN**.
   Broj koji piše pored imena naloga je **IG_USER_ID**.
4. Na GitHub-u: **Settings → Secrets and variables → Actions**
   - tab **Secrets**: dodajte `IG_ACCESS_TOKEN` i `IG_USER_ID` (kao u Delu 2)
   - tab **Variables** → **New repository variable**: ime `IG_API`, vrednost `instagram`
5. Ključ za automatsko čuvanje obnovljenog tokena:
   - Otvorite **https://github.com/settings/personal-access-tokens/new**
   - Ime: `instagram-token`, Expiration: najduže moguće (ili „No expiration“ ako je ponuđeno)
   - **Repository access → Only select repositories →** `instagram`
   - **Permissions → Repository permissions → Secrets → Read and write**
   - **Generate token**, kopirajte ga i dodajte kao secret `GH_PAT`.

Ostalo (probno pokretanje itd.) je isto kao u Delu 2.

---

## Česta pitanja

- **Kako da promenim tekst ili hashtagove?** Na GitHub-u otvorite `config.json` → ikonica olovke → izmenite → Commit. U tekstu možete koristiti `{naziv}`, `{opis}`, `{hashtagovi}` i `{link}`.
- **Kako da objavim baš određeni proizvod?** Actions → Run workflow → „objavi odmah“ i u drugo polje nalepite link proizvoda. Ili ga dodajte u `izabrani_proizvodi.txt`.
- **Kako da promenim razmak?** U `config.json` broj `razmak_dana` (2 = svaki drugi dan, oko 17-18h po našem vremenu).
- **Kako da pauziram?** Actions → Instagram automatski post → „…“ gore desno → **Disable workflow**.
- **Greška „Instagram API greška … token“?** Token je istekao ili je promenjena lozinka na Facebook-u — ponovite Deo 1, korake 2–4, i zamenite `IG_ACCESS_TOKEN` u Secrets.
- **Greška „Slika nije javno dostupna“?** Repozitorijum mora biti Public.

## Kasnije (druga faza)
Skripta je napravljena tako da se kasnije lako doda naizmenično objavljivanje video Reels-a (npr. AI avatar koji predstavlja proizvode, HeyGen i sl.).
