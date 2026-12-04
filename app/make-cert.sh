#!/bin/zsh
# Один раз создаёт самоподписанный сертификат «Meetscribe Local» для подписи Meetscribe.app.
#
# Зачем: macOS запоминает разрешения («Запись экрана», «Микрофон», «Документы») за подписью приложения.
# У подписи без сертификата (ad-hoc) «личность» приложения — хэш его кода, и каждая пересборка выглядит
# для системы новым приложением: разрешения приходится выдавать заново. С сертификатом подпись одна и та же.
#
# Сертификат и ключ кладутся в вашу связку ключей «Вход». Никуда не отправляются, действуют 10 лет.
# При первой подписи macOS спросит пароль связки («codesign хочет использовать ключ…») — нажмите
# «Разрешать всегда». Удалить потом: «Связка ключей» -> «Вход» -> «Мои сертификаты» -> Meetscribe Local.
set -euo pipefail
NAME="Meetscribe Local"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"

if security find-certificate -c "$NAME" "$KEYCHAIN" >/dev/null 2>&1; then
    echo "Сертификат «$NAME» уже есть — ничего не делаю. Дальше: app/build.sh"
    exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cat > "$TMP/cert.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CNF
# Системный /usr/bin/openssl (LibreSSL): его .p12 связка ключей понимает, у OpenSSL 3 из Homebrew — нет.
/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -keyout "$TMP/key.pem" -out "$TMP/cert.pem" -config "$TMP/cert.cnf" 2>/dev/null
# Пароль ниже защищает только временный файл .p12 на эти несколько секунд, это не секрет.
/usr/bin/openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$NAME" \
    -out "$TMP/id.p12" -passout pass:meetscribe
security import "$TMP/id.p12" -k "$KEYCHAIN" -P meetscribe -T /usr/bin/codesign

echo
echo "Готово: сертификат «$NAME» в связке «Вход»."
echo "Пометка «не доверенный» (CSSMERR_TP_NOT_TRUSTED) в списке — это нормально: для подписи своего"
echo "приложения доверие не нужно."
echo "Дальше: app/build.sh"
