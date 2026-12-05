#!/usr/bin/env bash
set -euo pipefail

fail() {
  echo "::error::$*" >&2
  exit 1
}

# This stable feed is published only after the source release and every mirrored byte verify.
stable_tag='^gitkb-desktop-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
if [[ ! ${TAG:-} =~ $stable_tag ]]; then
  echo "::error::Expected a stable gitkb-desktop-v<semver> tag" >&2
  exit 1
fi
version=${TAG#gitkb-desktop-v}
release_dir=$(mktemp -d "$RUNNER_TEMP/desktop-mirror.XXXXXX")
trap 'rm -rf "$release_dir"' EXIT
cd "$release_dir"
assets=(GitKB_universal.dmg GitKB_universal.dmg.sha256 GitKB_universal.app.tar.gz
  GitKB_universal.app.tar.gz.sig GitKB_operator-adapters_universal-apple-darwin.tar.gz
  GitKB_operator-adapters_universal-apple-darwin.tar.gz.sha256 checksums.txt latest.json)
patterns=()
for file in "${assets[@]}"; do patterns+=(--pattern "$file"); done

GH_TOKEN="$DESKTOP_SOURCE_TOKEN" gh api "repos/gitkb/harmony-desktop/releases/tags/$TAG" >source.json
jq -e --arg tag "$TAG" \
  '.tag_name == $tag and .draft == false and .prerelease == false and .published_at != null' source.json >/dev/null ||
  fail "Source release $TAG is not a published stable release"
GH_TOKEN="$DESKTOP_SOURCE_TOKEN" gh release download "$TAG" --repo gitkb/harmony-desktop "${patterns[@]}"
for file in "${assets[@]}"; do
  test -s "$file" || fail "Source release $TAG has no asset $file (or it is empty)"
  digest=$(shasum -a 256 "$file" | cut -d' ' -f1)
  jq -e --arg name "$file" --arg digest "sha256:$digest" \
    'any(.assets[]; .name == $name and .digest == $digest)' source.json >/dev/null ||
    fail "Downloaded $file does not match the source release's digest"
done
shasum -a 256 -c GitKB_universal.dmg.sha256 GitKB_operator-adapters_universal-apple-darwin.tar.gz.sha256 ||
  fail "A downloaded archive does not match its .sha256 file"
signature=$(<GitKB_universal.app.tar.gz.sig)
url="https://github.com/gitkb/gitkb-desktop-releases/releases/download/$TAG/GitKB_universal.app.tar.gz"
jq -e --arg version "$version" --arg signature "$signature" --arg url "$url" '
  .version == $version and
  (.platforms | keys == ["darwin-aarch64", "darwin-x86_64"]) and
  all(.platforms[]; .url == $url and .signature == $signature and (.signature | length > 0))
' latest.json >/dev/null || fail "latest.json does not name version $version, both darwin platforms, $url and the signature"

repo=$GITHUB_REPOSITORY
if gh release view "$TAG" --repo "$repo" --json apiUrl >view.json 2>view.err; then
  api_url=$(jq -er .apiUrl view.json)
elif grep -qi 'release not found' view.err; then
  jq -r '.body // ""' source.json >notes.md
  gh release create "$TAG" --repo "$repo" --title "$TAG" --draft --notes-file notes.md
  api_url=$(gh release view "$TAG" --repo "$repo" --json apiUrl --jq .apiUrl)
else
  cat view.err >&2
  exit 1
fi
gh api "$api_url" >public.json
jq -e --arg tag "$TAG" '.tag_name == $tag and .prerelease == false' public.json >/dev/null
draft=$(jq -r .draft public.json)
missing=()
for file in "${assets[@]}"; do
  # A failed upload can leave an empty starter. Only an unpublished draft may repair it.
  starter=$(jq -r --arg name "$file" \
    '.assets[] | select(.name == $name and .state == "starter" and .size == 0) | .id' public.json)
  if [[ -n "$starter" && "$draft" == true ]]; then
    gh api --method DELETE "repos/$repo/releases/assets/$starter" >/dev/null
    missing+=("$file")
    continue
  fi
  got=$(jq -r --arg name "$file" '.assets[] | select(.name == $name) | .digest // "none"' public.json)
  if [[ -z "$got" && "$draft" == true ]]; then
    missing+=("$file")
  elif [[ "$got" != "sha256:$(shasum -a 256 "$file" | cut -d' ' -f1)" ]]; then
    echo "::error::Release $TAG has different or missing $file; published bytes are never replaced" >&2
    exit 1
  fi
done
((${#missing[@]} == 0)) || gh release upload "$TAG" --repo "$repo" "${missing[@]}"
gh api "$api_url" >public.json
for file in "${assets[@]}"; do
  digest=$(shasum -a 256 "$file" | cut -d' ' -f1)
  jq -e --arg name "$file" --arg digest "sha256:$digest" \
    'any(.assets[]; .name == $name and .digest == $digest)' public.json >/dev/null ||
    fail "Public release $TAG does not have the verified $file"
done
printf '%s\n' "${assets[@]}" | LC_ALL=C sort >expected.txt
jq -r '.assets[].name' public.json | LC_ALL=C sort >actual.txt
diff -u expected.txt actual.txt || fail "Public release $TAG has assets other than the expected ones"
if [[ "$draft" == true ]]; then
  latest=true
  if gh release view --repo "$repo" --json tagName >latest.json.remote 2>latest.err; then
    latest_tag=$(jq -er .tagName latest.json.remote)
    if [[ ! $latest_tag =~ $stable_tag ]]; then
      echo "::error::Latest release has an unsupported tag: $latest_tag" >&2
      exit 1
    fi
    latest=$(jq -nr --arg current "$version" --arg latest "${latest_tag#gitkb-desktop-v}" \
      '($current | split(".") | map(tonumber)) >= ($latest | split(".") | map(tonumber))')
  elif ! grep -qi 'release not found' latest.err; then
    cat latest.err >&2
    exit 1
  fi
  gh release edit "$TAG" --repo "$repo" --draft=false --latest="$latest"
fi
