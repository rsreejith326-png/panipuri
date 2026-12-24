# Panipuri self-service POS

## Run it (PowerShell)
    pip install -r requirements.txt
    $env:ADMIN_PASSWORD="choose-a-strong-one"
    $env:UPI_ID="client-upi-id@bank"; $env:UPI_NAME="Shop name"
    python app.py

Customer menu: http://localhost:5000 · Orders and kitchen: /kitchen · Admin: /admin (any username).
To test from a phone on the same Wi-Fi, open http://YOUR-PC-IP:5000.

## Before going live
- Use HTTPS and a production server (`waitress-serve --port=5000 app:app` after `pip install waitress`).
- Use a host with a persistent disk, because orders are stored in SQLite.

## Deploy to Vercel
1. Create a Supabase project in Mumbai, click Connect and copy the **Transaction pooler** string (port 6543).
2. In this folder run `npx vercel login`, then `npx vercel` (accept the defaults).
3. In Vercel, open the project, Settings, Environment Variables and add DATABASE_URL, ADMIN_PASSWORD, UPI_ID and UPI_NAME.
4. Run `npx vercel --prod`. Set PUBLIC_URL to the address shown, then run `npx vercel --prod` again.
5. Open /qr on the live site and print the shop QR.
