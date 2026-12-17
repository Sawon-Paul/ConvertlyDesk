# Publishing to the Microsoft Store

Everything here builds from one command: `python store/build.py`. It writes the package to
`%LOCALAPPDATA%\UniversalConverterBuild` (outside OneDrive, because it is about 600 MB unpacked).

For the small package (about 170 MB), first unpack the FFmpeg "essentials" zip from
https://www.gyan.dev/ffmpeg/builds/ into `%LOCALAPPDATA%\UniversalConverterTools`. Without it the build
uses the FFmpeg installed on the PC, which works too but is bigger.

## Steps

1. **Developer account.** Sign up as an individual at https://storedeveloper.microsoft.com (free in most
   countries; Microsoft checks your ID).
2. **Reserve a name.** Partner Center > Apps and games > New product > MSIX or PWA app. The Store already has
   "Universal Converter!", so choose a distinct name.
3. **Copy your IDs.** Open Product management > Product identity and copy the values into `identity.json`:

   | Partner Center | identity.json |
   |---|---|
   | Package/Identity/Name | `identity_name` |
   | Package/Identity/Publisher (starts with `CN=`) | `publisher_id` |
   | Package/Properties/PublisherDisplayName | `publisher_name` |
   | The name you reserved | `app_name` |

   Also fill in `support_contact` (an address customers may see) and, if you have one, `source_url`.
4. **Build:** `python store/build.py`
5. **Privacy policy.** The Store requires a web address for it. The build writes `privacy-policy.html` next to the
   package. Put it on any public web page (GitHub Pages is free) and keep the address.
6. **Submit.** In the submission:
   - Packages: upload the `.msix`. The Store signs it.
   - Pricing: choose Free or a price. Properties: category Utilities & tools; privacy policy address.
   - Age ratings: answer the questionnaire (no violence, no chat, no user content sharing, no purchases).
   - Store listing: paste from `listing.md`; upload `images/`.
   - Submission options: paste both texts from `certification-notes.md`.

## Updates

Raise `version` in `identity.json` (for example 1.1.1), build again, and submit the new `.msix`.

## Testing the installed package on this PC

Turn on Settings > System > Advanced > Developer Mode, build, then run
`powershell -ExecutionPolicy Bypass -File store\test_installed.ps1`.
It installs the package, checks it from inside and removes it again.

## Licence

PyMuPDF (AGPL) and pdf2docx (GPL) are free to use only if the whole app is open source, so the app is published
under the AGPL v3 (see `LICENSE`). The package contains its own source code. You may charge for it, but you may not
make it closed source unless you replace or buy a licence for those two libraries.
