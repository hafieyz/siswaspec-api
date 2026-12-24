# Switching on review photos

Photos stay off, and reviews work as before, until all three steps are done.
Never paste a key into chat, an issue or a pull request.

## 1. Run the migration

In Railway, open the Postgres service's `psql`, as for earlier migrations, and
run everything in
[`migrations/2026-12-24_review_photos.sql`](../migrations/2026-12-24_review_photos.sql).
It ends with `COMMIT`. Running it twice does no harm.

## 2. Create the bucket

1. In the same Railway project: **Create → Bucket**.
2. Choose the region nearest the API. **It cannot be changed later.**

The bucket is private. Railway keeps no backup of it.

## 3. Connect it to the API

In the API service → **Variables**, add these five. Type `${{` in the value box
and pick the bucket's variable from the list, so no key is ever copied by hand:

| Variable on the API | The bucket's variable |
|---|---|
| `PHOTO_BUCKET` | `BUCKET` |
| `PHOTO_ENDPOINT` | `ENDPOINT` |
| `PHOTO_REGION` | `REGION` |
| `PHOTO_ACCESS_KEY_ID` | `ACCESS_KEY_ID` |
| `PHOTO_SECRET_ACCESS_KEY` | `SECRET_ACCESS_KEY` |

Deploy the change.

## For the admin page and site

They need the bucket's public address for their security rules. It looks like
`https://<bucket name>.t3.storageapi.dev`, where the bucket name is the value
of `BUCKET` in the bucket's **Credentials** tab. The name and address are not
secret; the access key and secret key are.

## Later

- **Switch photos off:** remove `PHOTO_BUCKET` from the API service and deploy.
  Reviews carry on, photos disappear from the site, files stay in the bucket.
- **Deleting a review by SQL:** remove its photo in the admin page first.
  Otherwise its two files stay in the bucket with nothing pointing to them.
- **Cost:** about 1.5 US cents a month until the photos pass 1 GB.
