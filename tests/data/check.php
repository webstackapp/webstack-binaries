<?php
// Uses the extensions that depend on bundled libraries. It must run on PHP 7.0
// and newer. Prints "all good" at the end.
error_reporting(-1);
set_error_handler(function ($type, $text, $file, $line) {
    throw new ErrorException($text, 0, $type, $file, $line);
});

function check($name, $ok)
{
    if (!$ok) {
        echo "FAILED: $name\n";
        while (function_exists('openssl_error_string') && $error = openssl_error_string()) {
            echo "  $error\n";
        }
        exit(1);
    }
}

function has($extension)
{
    return extension_loaded($extension);
}

check('hash', hash('sha256', 'a') === 'ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb');
check('password', password_verify('x', password_hash('x', PASSWORD_BCRYPT)));
if (defined('PASSWORD_ARGON2ID')) {
    check('argon2', password_verify('x', password_hash('x', PASSWORD_ARGON2ID)));
}
check('mail and exec', trim(shell_exec('echo ok')) === 'ok');

if (has('openssl')) {
    $key = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_RSA, 'private_key_bits' => 2048]);
    check('openssl key', $key !== false && openssl_pkey_export($key, $pem));
    $request = openssl_csr_new(['commonName' => 'a.test'], $key);
    check('openssl certificate', openssl_x509_export(openssl_csr_sign($request, null, $key, 1), $pem));
    check('openssl sign', openssl_sign('data', $signature, $key, OPENSSL_ALGO_SHA256));
    $tag = null;
    if (PHP_VERSION_ID >= 70100) {
        $text = openssl_encrypt('data', 'aes-256-gcm', str_repeat('k', 32), 0, str_repeat('i', 12), $tag);
        check('openssl encrypt', openssl_decrypt($text, 'aes-256-gcm', str_repeat('k', 32), 0, str_repeat('i', 12), $tag) === 'data');
    }
    $page = file_get_contents('https://webstackapp.github.io/', false, stream_context_create(['http' => ['ignore_errors' => true]]));
    check('https', strlen($page) > 0);
}
if (has('curl')) {
    $curl = curl_init('https://webstackapp.github.io/');
    curl_setopt($curl, CURLOPT_RETURNTRANSFER, true);
    check('curl: ' . curl_error($curl), curl_exec($curl) !== false && curl_getinfo($curl, CURLINFO_SSL_VERIFYRESULT) === 0);
}
if (has('gd')) {
    foreach (['png', 'jpeg', 'gif', 'webp', 'avif'] as $type) {
        $info = gd_info();
        if (!function_exists("image$type") || ($type === 'avif' && empty($info['AVIF Support'])) || ($type === 'webp' && empty($info['WebP Support']))) {
            continue;
        }
        $image = imagecreatetruecolor(32, 32);
        imagefilledrectangle($image, 0, 0, 15, 31, imagecolorallocate($image, 255, 0, 0));
        $file = tempnam(sys_get_temp_dir(), 'gd');
        call_user_func("image$type", $image, $file);
        $copy = call_user_func("imagecreatefrom$type", $file);
        unlink($file);
        check("gd $type", $copy && imagesx($copy) === 32);
        $color = imagecolorsforindex($copy, imagecolorat($copy, 4, 4));
        check("gd $type color", $color['red'] > 240 && $color['green'] < 15);
    }
    check('gd with FreeType', function_exists('imagettftext'));
}
if (has('mbstring')) {
    check('mbstring', mb_strtoupper('é', 'UTF-8') === 'É' && mb_ereg('^a+$', 'aaa'));
}
if (has('intl')) {
    check('intl', (new NumberFormatter('de_DE', NumberFormatter::DECIMAL))->format(1234.5) === '1.234,5');
}
if (has('iconv')) {
    check('iconv', iconv('UTF-8', 'ISO-8859-1//TRANSLIT', "\xc3\xa9") === "\xe9");
}
if (has('pdo_sqlite')) {
    $pdo = new PDO('sqlite::memory:');
    check('pdo_sqlite', $pdo->query('SELECT 1 + 1')->fetchColumn() == 2);
}
if (has('sqlite3')) {
    check('sqlite3', (new SQLite3(':memory:'))->querySingle('SELECT 1 + 1') === 2);
}
if (has('pdo')) {
    foreach (['mysql', 'pgsql', 'sqlite'] as $driver) {
        check("pdo $driver", in_array($driver, PDO::getAvailableDrivers(), true));
    }
}
if (has('zip')) {
    $file = tempnam(sys_get_temp_dir(), 'zip');
    unlink($file);
    $zip = new ZipArchive();
    $zip->open($file, ZipArchive::CREATE);
    $zip->addFromString('a.txt', 'text');
    $zip->close();
    $zip->open($file);
    check('zip', $zip->getFromName('a.txt') === 'text');
    $zip->close();
    unlink($file);
}
if (has('sodium')) {
    $key = sodium_crypto_secretbox_keygen();
    $nonce = str_repeat("\0", SODIUM_CRYPTO_SECRETBOX_NONCEBYTES);
    check('sodium', sodium_crypto_secretbox_open(sodium_crypto_secretbox('a', $nonce, $key), $nonce, $key) === 'a');
}
if (has('dom')) {
    $document = new DOMDocument();
    check('dom', $document->loadXML('<a><b>1</b></a>') && $document->getElementsByTagName('b')->length === 1);
}
if (has('xsl')) {
    $style = new DOMDocument();
    $style->loadXML('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:output method="text"/><xsl:template match="/"><xsl:value-of select="a/b"/></xsl:template></xsl:stylesheet>');
    $processor = new XSLTProcessor();
    $processor->importStylesheet($style);
    check('xsl', $processor->transformToXml($document) === '1');
}
if (has('soap')) {
    check('soap', class_exists('SoapClient'));
}
if (has('gmp')) {
    check('gmp', gmp_strval(gmp_pow('2', 100)) === '1267650600228229401496703205376');
}
if (has('zlib')) {
    check('zlib', gzdecode(gzencode('data')) === 'data');
}
if (has('bz2')) {
    check('bz2', bzdecompress(bzcompress('data')) === 'data');
}
if (has('igbinary')) {
    check('igbinary', igbinary_unserialize(igbinary_serialize([1, 'a' => 2])) === [1, 'a' => 2]);
}
if (has('msgpack')) {
    check('msgpack', msgpack_unpack(msgpack_pack([1, 'a' => 2])) === [1, 'a' => 2]);
}
if (has('redis')) {
    check('redis', class_exists('Redis'));
}
if (has('tidy')) {
    check('tidy', strpos((string) tidy_parse_string('<p>a'), '<title>') !== false);
}
if (has('xdebug')) {
    check('xdebug', version_compare(phpversion('xdebug'), '2.6', '>='));
}
check('opcache', has('Zend OPcache'));

echo "all good\n";
