# How to update the MercyMed website

This guide is for the clinic team (doctors, the administrator, the person who runs Instagram). No programming is needed. Almost everything you will want to change is in one file: **`js/data.js`**. Open it in any text editor, change the text between the quotes, save, and upload the file.

Every text is written three times: `ru` (Russian), `ky` (Kyrgyz), `en` (English). Change all three.

> Keep the quotes `"…"`, commas `,` and brackets `[ ] { }` exactly as they are. If the page goes blank after a change, a comma or quote is usually missing near the place you edited.

---

## Turn the discount line at the top on or off

In `js/data.js`, find `const PROMO`:

```js
const PROMO = {
  enabled: true,                 // false hides the line
  link: "services.html#lab",     // where "Details" leads
  ru: ["Скидка 30% на все анализы.", "Подробнее"],
  ky: ["Бардык анализдерге 30% арзандатуу.", "Толугураак"],
  en: ["30% off all lab tests.", "Details"],
};
```

The first text is the message, the second is the link text.

## Phone, e-mail, address, opening hours, price

In `js/data.js`, `const CLINIC` at the very top. The phone number written there is used on every page, in the "Call" buttons and in WhatsApp links (`whatsapp` is the same number with digits only).

## Add or change a doctor

In `js/data.js`, `const DOCTORS`. Copy one existing doctor (from `{` to `},`) and change it:

```js
{
  id: "aida",                       // short latin name, no spaces; used in links
  services: ["pediatrics"],         // ids of the services this doctor provides (see SERVICES)
  name: { ru: "Аида …", ky: "Аида …", en: "Aida …" },
  role: { ru: "Педиатр", ky: "Педиатр", en: "Pediatrician" },
  years: 8,                         // years of experience (optional)
  langs: ["ky", "ru"],               // languages of consultation: ky, ru, en, de, fr, zh
  rating: 9.8, reviews: 12,         // from odoctor.kg (optional)
  bio: { ru: "Два предложения о враче.", ky: "…", en: "…" },
  photo: TEAM_IMG + "aida.webp",    // optional; without a photo the initials are shown
},
```

Add `intl: true,` for a foreign doctor: they then also appear on the "International patients" page.

**Photo:** square, at least 400 × 400 px, saved as `img/team/aida.webp`. If you can, also save a 200 × 200 copy as `img/team/aida-200.webp`: phones then load the smaller file. Without it the site simply uses the big one.

The order of doctors in the file is the order on the site. To remove a doctor, delete their block.

## Prices and services

In `js/data.js`, `const SERVICES`. Each service has a name and a short description in three languages, `audience` (who it is for) and an optional `price`.

`book: true` means the service can be chosen in the booking form. Services that need a doctor's referral first (ultrasound, lab tests) do **not** have `book: true`: patients are asked to write on WhatsApp instead.

## News

In `js/data.js`, `const NEWS`. Each item has a date (`"2026-12-01"`), an image or an icon, and a title and text in three languages. The newest items come first automatically.

Posts from Instagram are added to the news on their own once Instagram is connected. The easiest way is to paste a free Behold feed link into `instagramFeed` at the top of `js/data.js` (steps in `deploy/README.md`).

## Frequently asked questions (booking page)

In `js/data.js`, `const FAQ`. Each entry is a question and an answer in three languages.

## Texts of buttons and headings

These are in `js/i18n.js` and `js/i18n-extra.js` (one block per language). Search for the current text, change it in all three languages.

## Check before uploading

Open `index.html` in a browser on your computer and click through the page you changed, in all three languages (flags at the top).
