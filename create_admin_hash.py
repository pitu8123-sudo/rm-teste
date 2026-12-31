from getpass import getpass

from accounts import hash_password


def main():
    password = getpass("Nova senha administrativa (mínimo 16 caracteres): ")
    confirmation = getpass("Repita a senha: ")
    if password != confirmation:
        raise SystemExit("As senhas não coincidem.")
    if len(password) < 16 or len(password) > 128:
        raise SystemExit("Use uma senha administrativa entre 16 e 128 caracteres.")
    print(hash_password(password))


if __name__ == "__main__":
    main()
