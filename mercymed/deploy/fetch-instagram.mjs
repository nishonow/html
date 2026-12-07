// Loads the latest posts of @mercymed.kg with the Instagram API (Instagram Login)
// and writes them into the site, so the "News" section and the hero badge show real posts.
//
//   IG_TOKEN=<long-lived token> node deploy/fetch-instagram.mjs mercymed-temp mercymed
//   BEHOLD_FEED=https://feeds.behold.so/<id> node deploy/fetch-instagram.mjs mercymed-temp mercymed
//
// Either source works: IG_TOKEN talks to Instagram directly, BEHOLD_FEED reads a Behold JSON feed
// (no Meta developer app needed). With BEHOLD_FEED the images are Behold's, so nothing expires.
//
// What it does for every site folder given:
//   1. downloads up to 8 latest posts (images are saved to img/instagram/, because
//      Instagram's own image links expire after a few days);
//   2. rewrites js/instagram.js in the same shape the site already reads.
//
// The token is never put in the website: it only lives in the GitHub secret IG_TOKEN.
// Long-lived tokens last 60 days; the script refreshes it on every run, which keeps it valid.
// Setup steps are in deploy/README.md.

import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const API = "https://graph.instagram.com";
const token = process.env.IG_TOKEN;
const beholdFeed = process.env.BEHOLD_FEED;
const sites = process.argv.slice(2);

if (!token && !beholdFeed) {
  console.log("Neither IG_TOKEN nor BEHOLD_FEED is set: nothing to do, the sample posts stay.");
  process.exit(0);
}
if (!sites.length) {
  console.error("Give at least one site folder, e.g. mercymed-temp");
  process.exit(1);
}

async function get(path, params = {}) {
  const url = new URL(`${API}${path}`);
  Object.entries({ ...params, access_token: token }).forEach(([k, v]) => url.searchParams.set(k, v));
  const res = await fetch(url);
  const body = await res.json();
  if (!res.ok || body.error) throw new Error(`${path}: ${body.error?.message || res.status}`);
  return body;
}

async function fromBehold() {
  const res = await fetch(beholdFeed);
  if (!res.ok) throw new Error(`Behold feed: ${res.status}`);
  const feed = await res.json();
  return {
    username: feed.username,
    media: (feed.posts || []).map((p) => ({
      id: p.id,
      caption: p.prunedCaption || p.caption,
      media_type: "IMAGE",
      media_url: p.sizes?.large?.mediaUrl || p.sizes?.medium?.mediaUrl || p.thumbnailUrl || p.mediaUrl,
      permalink: p.permalink,
      timestamp: p.timestamp,
    })),
  };
}

if (beholdFeed && !token) {
  const { username, media } = await fromBehold();
  await save(username, media);
  process.exit(0);
}

// keep the token alive (allowed once it is at least 24 hours old)
try {
  const refreshed = await get("/refresh_access_token", { grant_type: "ig_refresh_token" });
  const days = Math.round(refreshed.expires_in / 86400);
  console.log(`Token refreshed, valid for ${days} more days.`);
  if (refreshed.access_token !== token) console.log("::warning::Instagram returned a new token: update the IG_TOKEN secret.");
} catch (e) {
  console.log(`Token refresh skipped: ${e.message}`);
}

const me = await get("/me", { fields: "username" });
const media = await get("/me/media", {
  fields: "id,caption,media_type,media_url,thumbnail_url,permalink,timestamp",
  limit: "8",
});

await save(me.username, media.data);

async function save(username, list) {
  const posts = [];
  const images = [];
  for (const m of list) {
    const src = m.media_type === "VIDEO" ? m.thumbnail_url : m.media_url;
    if (!src) continue;
    const res = await fetch(src);
    if (!res.ok) continue;
    const ext = /\.webp(\?|$)/i.test(src) ? "webp" : "jpg";
    const file = `img/instagram/ig-${m.id}.${ext}`;
    images.push([file, Buffer.from(await res.arrayBuffer())]);
    posts.push({
      id: m.id,
      caption: m.caption || "",
      media_type: "IMAGE",
      media_url: file,
      permalink: m.permalink,
      timestamp: m.timestamp,
    });
  }

  const js = `// Latest Instagram posts, written by deploy/fetch-instagram.mjs on ${new Date().toISOString().slice(0, 10)}.
// Do not edit by hand: the next update replaces this file.
const INSTAGRAM = ${JSON.stringify({ username, sample: false, posts }, null, 2)};
`;

  for (const site of sites) {
    await mkdir(join(site, "img/instagram"), { recursive: true });
    for (const [file, data] of images) await writeFile(join(site, file), data);
    await writeFile(join(site, "js/instagram.js"), js);
    console.log(`${site}: ${posts.length} posts from @${username}`);
  }
}
