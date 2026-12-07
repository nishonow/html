# Real Instagram posts on the MercyMed site

The News section and the hero badge show posts from @mercymed.kg. Until Instagram is connected they show the sample posts in `js/instagram.js`. There are two ways to connect it. Both need @mercymed.kg to be a **Professional account** (Business or Creator). Instagram no longer lets websites read personal accounts.

**Step 0 (both ways):** in the Instagram app go to Settings → Account type and tools → Switch to professional account. This is free and can be switched back.

## Way 1: Behold (easiest, about 10 minutes, no programming)

1. Go to https://behold.so, sign up for free and click "Connect Instagram". Log in as @mercymed.kg.
2. Click **+ Add Feed** and choose **JSON**. Copy the feed link. It looks like `https://feeds.behold.so/AbC123…`.
3. Open `js/data.js`, find `instagramFeed: ""` near the top and paste the link between the quotes:
   `instagramFeed: "https://feeds.behold.so/AbC123…",`
4. Upload `js/data.js`. New posts now appear on the site by themselves.

Behold's free plan shows the latest 6 posts and allows about 1,200 feed loads a month. The site remembers the posts in each visitor's browser for 6 hours, so one visitor uses only one load. If the limit is ever reached, or Behold is down, the site quietly shows the saved posts instead. Nothing breaks.

**To use no monthly loads at all**, use the same Behold link with the GitHub Action from Way 2 instead of step 3. Add it as the repository secret `BEHOLD_FEED`, then do steps 5–6 below. The Action then saves the posts and images into the site twice a day.

## Way 2: Instagram API directly (for a developer)

1. Go to https://developers.facebook.com, create an app of type **Business**, and add the product **Instagram** → "API setup with Instagram login".
2. Under "Generate access tokens", add the @mercymed.kg account and generate a token. It is valid for 60 days, and the script refreshes it on every run.
3. In the GitHub repository, go to Settings → Secrets and variables → Actions → New repository secret. Name it `IG_TOKEN` and paste the token.
4. (Way 1 with the Action: add the secret `BEHOLD_FEED` instead.)
5. Copy `deploy/mercymed-instagram.yml` to `.github/workflows/` at the root of the repository, then commit and push.
6. Go to Actions → "MercyMed Instagram posts" → Run workflow. From then on it runs by itself at 09:00 and 21:00 Bishkek time.

The Instagram token (Way 2) is stored only as a GitHub secret, never in the website. The Behold link is not secret: it only reads the public posts.

## Run it by hand

```
BEHOLD_FEED=https://feeds.behold.so/… node mercymed-temp/deploy/fetch-instagram.mjs mercymed-temp mercymed
IG_TOKEN=… node mercymed-temp/deploy/fetch-instagram.mjs mercymed-temp mercymed
```

Sources: Meta's Instagram Platform docs (Instagram API with Instagram Login; the old Basic Display API was shut down on 4 December 2024) and Behold's JSON feed docs.
