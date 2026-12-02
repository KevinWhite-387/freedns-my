# freedns.my

[![organisation](https://img.shields.io/badge/organisation-freedns--my-blue)](https://github.com/freedns-my)

A small, deliberately plain registry for free second-level names, run by the **[freedns-my](https://github.com/freedns-my)** organisation.

| | |
| --- | --- |
| Live service | <https://freedns.my> |
| Request a name | <https://freedns.my/request.php> |
| Request an invitation | [open an issue](https://github.com/freedns-my/freedns/issues/new?template=invite-request.yml) |
| Report abuse | <https://freedns.my/abuse.php> |

Visitors request a name, it goes live immediately, and the holder manages DNS records from a console.
Plain PHP 8.2 and MySQL; no framework, no build step, no JavaScript on the public pages.

## What is inside

| Area | Where |
| --- | --- |
| Public pages (home, domain list, WHOIS, request, status, docs) | `*.php` in the root |
| Holder console (names, records, quotas, API tokens) | `account/` |
| Operator back office | `admin/` |
| Shared code | `inc/` (bootstrap, database, publishing, mail, invites, …) |
| Schema and upgrades | `*.sql` (start with `schema.sql`, then the `upgrade-*.sql` you need) |
| Other languages | `ja/`, `ko/`, `ms/`, `zh/`, `zh-hant/` (thin wrappers that force a language) |
| Invitation bot | `.github/workflows/invite-bot.yml` + `.github/scripts/invite_bot.py` |

## Requirements

- PHP **8.2** with `pdo_mysql`, `curl`, `mbstring`, `openssl`, `json`
- MySQL 5.7+ or MariaDB 10.3+
- nginx or Apache with the site root as the document root

## Install, in short

```bash
# 1. put the tree in the document root, then create the database
mysql -uroot -p -e "CREATE DATABASE freedns_my CHARACTER SET utf8mb4"

# 2. import the schema, then any upgrades you want
mysql -uroot -p freedns_my < schema.sql
mysql -uroot -p freedns_my < upgrade-invites.sql        # invitation codes (optional)

# 3. point the code at the database
cp inc/config.sample.php inc/config.php
#    edit host / name / user / password

# 4. create the first operator account
php tools-create-admin.php            # or: INSERT INTO admins ... with a password_hash

# 5. open the site
