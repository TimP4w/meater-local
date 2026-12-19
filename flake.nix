{
  description = "MEATER Local: Home Assistant custom integration for MEATER thermometers";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      domain = "meater_local";
      manifest = lib.importJSON ./custom_components/${domain}/manifest.json;

      # Tracked sources only: no __pycache__, venvs, `result` links or the re/ workspace.
      noBytecode = lib.fileset.fileFilter (f: !(lib.hasSuffix ".pyc" f.name));
      src = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.intersection (noBytecode ./.) (
          lib.fileset.unions [
            ./custom_components
            ./tests
            ./pytest.ini
            ./hacs.json
            ./README.md
            ./LICENSE
          ]
        );
      };

      # Home Assistant from nixpkgs, with the integrations this one depends on
      # (manifest `dependencies` + what the tests load), and the HA test harness.
      # requirements_test.txt pins the same stack for pip users.
      haComponents = [
        "bluetooth"
        "bluetooth_adapters"
        "usb"
      ];
      haTestDeps =
        pkgs:
        let
          ha = pkgs.home-assistant;
          ps = ha.python3Packages;
        in
        [
          ps.homeassistant
          ps.pytest-homeassistant-custom-component
          ps.pytest
        ]
        ++ lib.concatMap (c: ha.getPackages c ps) haComponents;

      mkComponent =
        pkgs:
        pkgs.buildHomeAssistantComponent {
          owner = "TimP4w";
          inherit domain;
          inherit (manifest) version;
          inherit src;

          nativeCheckInputs = [ pkgs.home-assistant.python3Packages.pytestCheckHook ] ++ haTestDeps pkgs;

          meta = {
            description = "MEATER thermometers over Bluetooth and MEATER Link, no cloud";
            homepage = "https://github.com/TimP4w/meater-local";
            license = lib.licenses.gpl3Only;
          };
        };
    in
    {
      packages = forAllSystems (pkgs: rec {
        # HACS-style release asset: the integration's files at the zip root, as HACS
        # expects for `"zip_release": true, "filename": "meater_local.zip"` in hacs.json.
        zip =
          pkgs.runCommand "${domain}-${manifest.version}.zip"
            {
              nativeBuildInputs = [ pkgs.zip ];
            }
            ''
              mkdir -p $out
              cd ${src}/custom_components/${domain}
              # Fixed timestamps for a reproducible archive.
              export SOURCE_DATE_EPOCH=315532800
              zip -X -r -D $out/${domain}.zip . -x '*/__pycache__/*' '*.pyc'
            '';

        # For NixOS: services.home-assistant.customComponents = [ <this> ];
        # Builds custom_components/meater_local and runs the pytest suite against
        # nixpkgs' Home Assistant.
        component = mkComponent pkgs;

        default = zip;
      });

      checks = forAllSystems (
        pkgs:
        let
          system = pkgs.stdenv.hostPlatform.system;
        in
        {
          # Full pytest suite (pytest-homeassistant-custom-component) offline in the sandbox.
          tests = self.packages.${system}.component;

          zip = self.packages.${system}.zip;

          ruff = pkgs.runCommand "${domain}-ruff" { nativeBuildInputs = [ pkgs.ruff ]; } ''
            cd ${src}
            # Correctness rules only: syntax errors and pyflakes.
            ruff check --no-cache --select E9,F custom_components tests
            touch $out
          '';

          # hacs.json / manifest.json sanity, independent of Home Assistant.
          metadata =
            pkgs.runCommand "${domain}-metadata"
              {
                nativeBuildInputs = [ pkgs.python3 ];
              }
              ''
                python3 - ${src} <<'EOF'
                import json, pathlib, sys
                root = pathlib.Path(sys.argv[1])
                hacs = json.loads((root / "hacs.json").read_text())
                comps = [p for p in (root / "custom_components").iterdir() if p.is_dir()]
                assert len(comps) == 1, f"HACS wants exactly one integration, found {comps}"
                comp = comps[0]
                m = json.loads((comp / "manifest.json").read_text())
                errors = []
                for key in ("domain", "name", "codeowners", "documentation", "issue_tracker",
                            "iot_class", "requirements", "version", "integration_type"):
                    if key not in m:
                        errors.append(f"manifest.json: missing {key!r}")
                if m.get("domain") != comp.name:
                    errors.append(f"manifest domain {m.get('domain')!r} != directory {comp.name!r}")
                if "name" not in hacs:
                    errors.append("hacs.json: missing 'name'")
                for f in ("__init__.py", "strings.json", "translations/en.json"):
                    if not (comp / f).is_file():
                        errors.append(f"missing {comp.name}/{f}")
                for f in ("strings.json", "translations/en.json"):
                    p = comp / f
                    if p.is_file():
                        json.loads(p.read_text())
                if errors:
                    sys.exit("\n".join(errors))
                print(f"ok: {m['domain']} {m['version']}, HA >= {hacs.get('homeassistant')}")
                EOF
                PYTHONPYCACHEPREFIX=$TMPDIR/pyc python3 -m compileall -q ${src}/custom_components ${src}/tests > /dev/null \
                  || { echo "compileall failed"; exit 1; }
                touch $out
              '';
        }
      );

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.home-assistant.python3Packages.python.withPackages (_: haTestDeps pkgs))
            pkgs.ruff
          ];
          # In a merged python env pytest loads the respx plugin (which imports httpx)
          # before HA's plugin, whose `httpx2.alias_httpx()` must run first. Load HA's
          # plugin early and skip its entry point so it isn't registered twice.
          PYTEST_ADDOPTS = "-p pytest_homeassistant_custom_component.plugins -p no:homeassistant";
          shellHook = ''
            cat >&2 <<'EOF'
── meater-re ───────────────────────────────────────────
  test     pytest -q
  lint     ruff check custom_components tests
  build    nix build                        result/meater_local.zip
           nix build .#component            NixOS HA component
  check    nix flake check
EOF
          '';
        };
      });

      formatter = forAllSystems (pkgs: pkgs.nixfmt);
    };
}
