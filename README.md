# Universal Player Updates

This repository hosts independent update streams for two separate apps:

- **Original Universal Player**: `latest.json` and the `Universal-Player.apk` asset.
- **Universal Player Advanced** (embedded Universal Player + CloudStream): `advanced-latest.json` and the `Universal-Player-Advanced.apk` asset.

The Advanced app uses its own versionCode/versionName sequence and release tags in the form `advanced-vX.Y.Z`. Publishing an Advanced release must not replace or increment the Original Universal Player manifest or APK.

Shared online catalog files (for example `catalog-version.json`, IPTV and sports data) remain separate from either app's APK update manifest, so catalog updates can be consumed by both apps without changing either APK.
