# Sourced by test.sh before starting the private cluster. Unix sockets
# stay inside the private directory. TCP only accepts SCRAM over TLS.
openssl rand -hex 24 > "$dir/password"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=spsql-test-ca \
  -keyout "$dir/ca.key" -out "$dir/ca.crt" 2>"$dir/openssl.log"
openssl req -newkey rsa:2048 -nodes -subj /CN=localhost \
  -keyout "$dir/server.key" -out "$dir/server.csr" 2>>"$dir/openssl.log"
echo 'subjectAltName=DNS:localhost' > "$dir/ext"
openssl x509 -req -in "$dir/server.csr" -CA "$dir/ca.crt" -CAkey "$dir/ca.key" \
  -CAcreateserial -days 1 -extfile "$dir/ext" -out "$dir/server.crt"
# A valid but unrelated issuer checks trust independently of hostname checks.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=other-test-ca \
  -keyout "$dir/other.key" -out "$dir/other.crt" 2>>"$dir/openssl.log"
