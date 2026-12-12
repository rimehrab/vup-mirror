# vup

Every [VUP](https://voiduserpackages.org/) category folded into one XBPS repo.

Upstream, VUP publishes a separate repo per category (`browsers-x86_64-current`,
`editors-x86_64-current`, and so on). Every six hours the `sync` workflow here
pulls all of them and publishes the lot as a single release, `x86_64-current`.

Packages and their `.sig2` files are copied as-is. Only the index is rebuilt, and
it carries VUP's own public key, so xbps verifies everything against the same
"VUP Builder" key you'd import from upstream. No key of mine is involved.

## Use it

```
# /etc/xbps.d/20-vup.conf
repository=https://github.com/rimehrab/vup-mirror/releases/download/x86_64-current
```

```
sudo xbps-install -S
```

On the first sync xbps asks you to import the key. It should say it's signed by
`VUP Builder` with fingerprint `78:b8:1b:87:74:ff:ce:49:f8:f9:06:9a:04:7f:7e:1e`.

Keep the file numbered after the official repos (`00-repository-main.conf`).
xbps takes a package from the first repo that has it, and VUP ships its own
`xbps-triggers`, so this keeps the official one in charge.

## What the sync checks

- The category list comes from VUP's `vup/srcpkgs/` on every run. A new
  category shows up once VUP has built it; a removed one drops out and its
  packages are deleted from the release. If a category's release exists but
  its index is briefly missing (VUP mid-upload), the run waits and then fails
  rather than deleting anything.
- Each upstream category must be signed with the key pinned in `vup.pem`. If VUP
  ever rotates keys the sync stops instead of quietly trusting the new one.
- Packages are only taken from the category their template currently lives in,
  so builds left behind in old or emptied categories are skipped.
- Every copied package has to match the upstream checksum and verify against
  `vup.pem` before it's uploaded.
- xbps itself (in a Void container) has to read the merged index and see the
  expected version of every package before anything is published.
- Only new or changed packages get uploaded. The index goes up after them, then
  anything no longer listed is deleted.

## Notes

- The repo has to stay public so xbps can download from it without auth.
- GitHub pauses scheduled workflows in public repos after 60 days without
  commits. If that happens, re-enable `sync` from the Actions tab.
- For aarch64, add it to the `arch` matrix in `.github/workflows/sync.yml`. It
  publishes as `aarch64-current`.
