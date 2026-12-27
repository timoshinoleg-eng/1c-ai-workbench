# Подписание и отзыв подписанного Windows-выпуска

Этот документ фиксирует минимальный контур подписи. Он не создаёт,
не покупает и не импортирует сертификат; реальное подписание и проверка на
чистых VM возможны только с настоящим production-сертификатом и остаются
`NOT_RUN` до его предоставления.

## Что подписывается

1. `1c-ai-workbench-setup-<version>.exe` — Authenticode, SHA-256 и RFC 3161
   timestamp от доверенного TSA.
2. `bsl-indexer.exe` — то же самое **до** упаковки в installer. Подпись
   меняет байты и SHA-256, поэтому порядок такой: build indexer → sign
   indexer → проверить подпись → вычислить новый SHA-256 → упаковать
   подписанный indexer → подписать installer.
3. Manifest/checksums — не PE-файлы. Их целостность обеспечивается
   SHA-256, `checksums.txt`, неизменяемым artifact-ом и (в будущем)
   OIDC-backed attestation. Не следует выдавать обычный SHA-256 за подпись.

Используется только сертификат code-signing, выданный доверенным CA и
принадлежащий издателю. Самодельный (self-signed) сертификат, тестовый
сертификат из репозитория и отключение Defender/SmartScreen не являются
production-подписью. Закрытый ключ хранится только в защищённом контуре:
CA-issued сертификат в защищённом environment/HSM; PFX — только для
ephemeral runner, импортируется шагом с required reviewers и удаляется в
`always()`.

## Независимая проверка допустимого signer identity

`release/allowed-signers.json` — утверждаемый в репозитории **вне**
кандидата список. Пустой список означает fail-closed: подписанный
candidate не собирается, пока владелец не внесёт туда реальный
subject/issuer/thumbprint одобренного сертификата. В репозитории намеренно
нет выдуманного production thumbprint.

`scripts/release_signer_policy.ps1`:

- отклоняет пустой/невалидный policy;
- умеет проверить сертификат (`Assert-ReleaseCertificate`) до появления подписи;
- сравнивает фактические `SignerCertificate.Subject`, `Issuer` и
  `Thumbprint` с exact approved записью (thumbprint без учёта регистра);
- требует `Status=Valid` и `TimeStamperCertificate`;
- возвращает только совпавшую запись либо завершает workflow ошибкой.

Перед вызовом `signtool` и `sign_release_executable.ps1`, и
`19_build_windows_installer.ps1` достают выбранный сертификат из protected
Windows certificate store и проверяют его subject/issuer/thumbprint против
policy. Неодобренный сертификат отклоняется до подписи.
`build-candidate.yml` читает policy, подписывает по ней installer и standalone
`bsl-indexer.exe`, после чего записывает фактические поля подписантов в
`candidate-manifest.json`. `publish-verified.yml` заново читает policy из
**candidate commit** (а не из доверия к manifest), проверяет обе подписи, их
timestamp и соответствие manifest. Дополнительно policy из актуального
`origin/main` должна разрешать обе фактические подписи; историческая policy
сама по себе публикацию не открывает.

Без реального сертификата проверка policy тестируется в
`tests/test_release_signer_policy.py` на синтетических объектах/JSON-политике;
настоящая `Get-AuthenticodeSignature` проверка — `NOT_RUN`.

## Версия, хеши и происхождение

После скачивания точного candidate artifact:

1. Записать run ID, attempt, workflow, `head_sha`, artifact id и digest ZIP.
   Проверить, что это `build-candidate.yml` этого репозитория и `main`;
   `candidate-manifest.json` содержит тот же commit, version, run_id и
   artifact_name.
2. Для `1c-ai-workbench-setup-<version>.exe` и `bsl-indexer.exe`:
   `Get-AuthenticodeSignature` → `Status=Valid`, timestamp certificate есть,
   signer равен allowed policy; дополнительно
   `signtool verify /pa /v /all <file>`.
3. Сверить `FileVersion`/`ProductVersion` и `code-index 0.45.0` с manifest,
   release notes и тегом. Тег — annotated, не двигается после публикации.
4. Для каждого asset-а пересчитать `Get-FileHash -Algorithm SHA256` и
   сравнить с `checksums.txt`, затем с независимо сохранённой записью/artifact
   digest. Проверить `RELEASE_SBOM.cdx.json.sha256` против SBOM. Все
   обязательные файлы должны быть в checksums, лишние/дубликаты запрещены.
   `verify_release_evidence.py` должен подтвердить, что SBOM-хеши indexer,
   profile, `Cargo.lock`, `requirements-production.lock`, Rust/Python notices
   и wheelhouse-манифеста равны скачанным артефактам либо Git-блобам
   зафиксированного candidate commit; пересборка и подпись для этого не
   выполняются.
5. Проверить `git merge-base --is-ancestor <commit> origin/main`, точный tree
   и неизменность артефактов при `publish-verified.yml`: публикатор не
   запускает cargo build, installer build, импорт PFX или signtool sign.
6. Сверить `release_profile=offline-mvp`, `indexer_features=none` и target из
   SBOM с `configs/offline-mvp-release.json`. Для offline MVP optional
   `enrichment` не включается: оба build-а используют
   `cargo build --release --locked -p bsl-indexer --no-default-features --target x86_64-pc-windows-msvc`
   с `RUSTFLAGS="-C target-feature=+crt-static"`. Оба пути проверяют PE-импорты
   `verify_indexer_pe_imports.py` до упаковки; публикатор повторяет проверку подписанного
   EXE. До production нужны независимая офлайн-приёмка и проверка условий Microsoft
   для распространения статического CRT и соответствующих уведомлений
   (см. RELEASE_CONTRACT_V1.md).

## Отзыв дефектного релиза

Отзыв — это предупреждение клиентов и замена артефактов, а не удаление
единственной копии. Старый tag не переиспользуется и не перезаписывается.

1. Остановить продвижение: убрать ссылку с «latest»/страницы загрузки,
   прекратить рассылку; сохранить старые файлы и логи для расследования и
   обнаружения копий у клиентов.
2. Создать запись отзыва в неизменяемом журнале и GitHub Security Advisory
   (или release notes): UTC, инициатор, severity, причина, затронутые
   tag/commit/version, SHA-256 installer и indexer, известные признаки
   компрометации, URL advisory, заменяющая версия/срок.
3. Уведомить клиентов с конкретными версиями/хешами: остановить
   использование, сохранить логи; дать ссылку на advisory и замену.
   Поставить отметку `REVOKED` в release notes старого тега.
4. Исправление — новый commit → новый signed candidate → новая чистая
   VM-проверка → новый `vX.Y.Z` (обычно patch). Публиковать только его;
   проверить новый SHA/подпись и что это не те же байты.
5. Если скомпрометирован закрытый ключ: прекратить подписи, инициировать
   отзыв сертификата у CA по договору издателя (CRL/OCSP), предупредить
   клиентов, что старые подписи недоверенные; выпустить новый signer.
   Отзыв релиза из-за кода не требует отзыва сертификата, и наоборот.
6. После инцидента сохранить hashes/логи/список уведомлённых, обновить
   signer profile и checklist. Пост-инцидентная запись обязательна.

Клиентская проверка отзыва: получить advisory по независимому каналу,
сверить его URL/подпись/commit, затем убедиться, что replacement подписан
ожидаемым новым signer и имеет опубликованный SHA-256.
