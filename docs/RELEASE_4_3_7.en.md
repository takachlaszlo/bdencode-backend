# Accofil BDEncode 4.3.7 release notes

Fix: the automatic image upload stopped on an image that was too big or on a host that refused it.

## The bug

On the Scarecrow UHD encode ImgBB refused a single image, the 32.7 MB screenshot ("File too big - max 32 MB"). 39 images were already there, so the job stopped. Restarted in automatic mode, the upload chose ImgBB again. Catbox then answered HTTP 412, and Freeimage finally took the images.

- BDEncode read ImgBB's 32 MB limit as 33,554,432 bytes. ImgBB took a 31,465,345-byte image and refused a 32,734,885-byte one: its limit is 32,000,000 bytes.
- When a host definitively refused the first image, automatic mode did not try the next host.
- The reason given by Catbox and Freeimage was missing from the error message.
- The finished MKV was copied and verified inside the "Image upload and finalization" step without a progress meter. With a large file this looked like a stuck upload for minutes.

## The fix

- The limit is 32,000,000 bytes for ImgBB and 64,000,000 for Freeimage. Automatic mode skips a host that cannot take the largest image.
- The largest image is always uploaded first. If a host refuses it for its size, nothing is there yet and the whole package goes to the next host.
- In automatic mode a definitive refusal of the first image moves on to the next host. The skipped host and its reason are recorded in the job's events. If every host refuses, the job asks for review and lists the reasons. A host chosen by hand is never switched.
- The error message includes the text answered by Catbox and Freeimage, without credentials.
- "Copying the finished release" is its own step with a progress meter.
- The web UI's `react-router` dependency moved from 8.3.0 to 8.5.1 because of published security advisories.

## Checklist

1. `GET /api/v1/capabilities` `backend_version`: `4.3.7`.
2. At the end of the next UHD job, "Copying the finished release" appears as a separate step after "Image upload".
