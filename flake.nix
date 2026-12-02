{
  description = "git-metadata-extractor development tools (Python 3.12, matching CI)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { nixpkgs, flake-utils, ... }:
    # The pinned nixpkgs no longer supports Intel macOS.
    flake-utils.lib.eachSystem [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ] (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python312;
      in
      {
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [
            python uv just git gh ripgrep jq curl docker-client docker-compose
          ];

          env = {
            # UV_PYTHON would make uv pip target the read-only Nix interpreter.
            UV_PYTHON_DOWNLOADS = "never";
          } // pkgs.lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
            # Linux wheel runtime libraries; index dependencies belong to sources.
            LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [
              pkgs.stdenv.cc.cc.lib pkgs.zlib pkgs.openssl
            ];
          };

          shellHook = ''
            # Never delete or rebuild an existing environment on shell entry.
            if [ -x .venv/bin/python ] && [ "$(.venv/bin/python -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" = "3.12" ]; then
              export VIRTUAL_ENV="$PWD/.venv"
              export PATH="$VIRTUAL_ENV/bin:$PATH"
            elif [ -e .venv ]; then
              echo "Existing .venv is not a usable Python 3.12 environment; left unchanged and not activated."
            else
              echo 'Create the environment: uv venv --python "${python}/bin/python3.12" .venv'
              echo 'Then activate it: source .venv/bin/activate'
            fi

            echo "git-metadata-extractor development shell"
            echo "  just install-dev     install extractor development dependencies"
            echo "  just sources-setup   fetch the independently pinned sources checkout"
            echo "  just sources-check   verify the sources revision/version"
            echo "  just test-docker     run offline tests in Docker"
            echo "  just serve-dev       serve the extractor on port ''${PORT:-1234}"
            echo "Copy .env.example to .env if needed; see docs/getting-started.md."
            echo "Docker commands need a running, accessible daemon; this shell does not start services."
          '';
        };
      });
}
