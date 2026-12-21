<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/uma-dark.webp">
  <img src="docs/uma-light.webp" alt="Uma">
</picture>

# Uma for Home Assistant

This repository is the starting point for local control of Uma speakers in
Home Assistant. It contains only the integration package and Marketplace
metadata. There is no setup flow, speaker discovery, or playback control yet.

For direct speaker control in Python, see [py-uma](https://github.com/uma-audio/py-uma).

<!-- ha-marketplace:exclude-start -->
## Test the package

After the first release, open the repository in a test instance of Home
Assistant and add it as a custom integration in the Marketplace.

[![Open Uma in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=uma-audio&repository=ha-uma&category=integration)

To check a local build, copy `custom_components/uma` into the test instance's
`custom_components` directory and restart Home Assistant. The package should
contain `manifest.json`, `__init__.py`, and `brand/` directly under `uma/`.
There is nothing to configure or add to YAML.

## Release

1. Set `version` in [manifest.json](custom_components/uma/manifest.json) to
   the next `X.Y.Z` version. Merge the change and wait for HACS and Hassfest.
2. From the validated commit on `main`, run `git tag -a X.Y.Z` and write the
   release notes in the tag message. Push it with
   `git push origin X.Y.Z` with that exact version, without a `v` prefix.
3. The workflow repeats both checks, verifies the tag, and publishes a
   GitHub release with `uma.zip`. Its root contains the contents of
   `custom_components/uma/` and the license. Test the download.

Once speaker support is ready, document setup and follow the
[Marketplace catalog guide](https://contributors.home-assistant.io/marketplace/guides/catalog/)
to submit `uma-audio/ha-uma` to the `integration` list in `hacs/default`.
<!-- ha-marketplace:exclude-end -->

## License

[Apache License 2.0](LICENSE)
