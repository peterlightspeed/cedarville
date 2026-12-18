# Cedarville: set-up guide (reminders, weekly reports, Meta ads)

Do these in order. Each part has a "✅ How to check" line, so you know it worked before you move on.

## 1. Push the new code
```bash
cd ~
unzip -o cedarville-updated.zip -d /tmp/cv
cp -a /tmp/cv/cedarville-main/. ~/cedarville/
cd ~/cedarville
git add -A
git commit -m "Reminders, weekly report, class leaderboard, pixel on site"
git pull origin main --no-rebase --allow-unrelated-histories -X ours
git push origin main
```
✅ GitHub shows your latest commit, and Render starts a new deploy by itself (Render dashboard > your service > Events).

## 2. Brevo (the email service)
1. Create a free account at brevo.com (300 emails a day free).
2. **Senders, Domains & Dedicated IPs > Senders > Add a sender.** Use a real address you can open (for example `info@cedarvilleprivateschool.com`). Click the link Brevo emails you to verify it.
3. Better delivery (so emails do not land in spam): in the same place choose **Domains > Add a domain** and add the DNS records Brevo shows you (SPF/DKIM/DMARC) where you manage your domain.
4. **SMTP & API > API Keys > Generate a new API key.** Copy it now; Brevo shows it only once.

✅ Brevo shows your sender as "Verified".

## 3. Render (your API server)
Render dashboard > your **cedarville** service > **Environment**. Add or check these:

| Name | Value |
|---|---|
| `BREVO_API_KEY` | the key from step 2 |
| `MAIL_FROM_EMAIL` | the verified sender address |
| `MAIL_FROM_NAME` | Cedarville Private School |
| `CRON_SECRET` | any long random text (or let Render generate it). **Copy it.** |
| `API_PUBLIC_URL` | `https://cedarville.onrender.com` (your real Render address, no `/` at the end) |
| `WEEKLY_REPORT_DAY` | `6` for Sunday (0 = Monday ... 5 = Saturday) |
| `ADMIN_EMAILS` | your own email (so you can use the admin tools) |
| `APP_URL` | `https://www.cedarvilleprivateschool.com/app/` (used in every email link and in invite links) |

Save, and let Render redeploy.

✅ Open `https://cedarville.onrender.com/api/health`. It should say ok.

## 4. GitHub (the daily timer)
Your repo > **Settings > Secrets and variables > Actions > New repository secret**. Add two:
- `BACKEND_URL` = `https://cedarville.onrender.com`
- `CRON_SECRET` = the same text you put in Render

Then go to the **Actions** tab, open **Daily reminders**, and press **Run workflow**.

✅ The run turns green. (If GitHub asks you to enable workflows, press the green button.)

## 5. Test everything safely
**a) Practice run, sends nothing** (replace SECRET):
```bash
curl -X POST "https://cedarville.onrender.com/api/notify/run?dry_run=true&weekly=true" -H "X-Cron-Secret: SECRET"
```
You get numbers back, such as `"would_send": 3`. The first call may take up to a minute while the free server wakes up.

**b) Send yourself a test email:** open `https://cedarville.onrender.com/api/docs`, log in through `POST /api/auth/login` (press *Try it out*, enter your admin email and password, copy the `token`), press the **Authorize** button at the top and paste the token, then run `POST /api/notify/test`.

**c) Real run:** the same curl command as (a) without `dry_run=true`. Your parents' reminders and (with `weekly=true`) the weekly progress email go out. Run it once and check your inbox.

✅ You receive the email, the **Unsubscribe** link works, and running it a second time the same day sends nothing new.

## 6. What is automatic from now on
- **Every day, 4:00 pm Nigerian time:** quiz reminders, homework due today/tomorrow, tutors' "not handed in" list.
- **Every Sunday:** the weekly progress email (days played, quizzes, stars, accuracy, streak, strongest subject, what to practise, homework handed in).
- **In the app:** the 🔔 bell (live list), the Class tab leaderboard with podium, and a class rank card on Home.
- Parents can switch emails off in **Grown-ups > Reminders**, or with the Unsubscribe link.

## 7. Student leaderboards: how children see each other
- **Class leaderboard:** the teacher creates a class (Teacher area) and gives parents the class code. A parent adds their child in **Grown-ups > Join your child's class** and ticks whether the child shows on the board. Classmates then see first name, buddy picture, stars and streak, only inside their own class.
- **Weekly League:** a parent switches it on per child. Other children see only a made-up nickname and a flag, so children from different classes and countries can compete safely.
- Real full names, photos and chat are deliberately not shown to other children. This matches your privacy page.

## 8. Meta ads
1. **Test the pixel:** install the Chrome extension "Meta Pixel Helper", open `https://www.cedarvilleprivateschool.com`. It should show pixel `2153901078874635` firing PageView. Turn your ad blocker off first.
2. Events Manager > your pixel > **Test events** > enter the site address. Events appear within seconds.
3. Use ad links with tags, so you can see which ads bring sign-ups:
   `https://www.cedarvilleprivateschool.com/?utm_source=facebook&utm_medium=paid&utm_campaign=admissions-jan`
4. For the kids' app, link to `https://www.cedarvilleprivateschool.com/app/?utm_source=facebook&utm_medium=paid&utm_campaign=app-parents`. The app remembers the tag with each new parent account (it has no ad pixel on purpose: it is a children's area).
5. In Ads Manager choose the objective **Leads** (enquiry form) or **Traffic**, and pick the pixel event that matches.
6. Because you collect visitors' data in Nigeria, add a short cookie/privacy notice on the website (NDPA) before spending serious money.

## 9. New game features (nothing to set up, but good to know)
- **Hearts ❤️:** 5 hearts, spent only in free *practice* rounds (never in the daily quiz, homework or tricky-ones practice). A round is never cut short. A heart refills every 15 minutes, and finishing a tricky-ones round wins one back. Premium families have unlimited hearts.
- **Gems 💎:** earned by playing (1 per right answer, +2 for a perfect round, +5 for the daily quiz). Spend them in the **Shop** on a full heart refill (10 💎) or a **streak freeze** 🧊 (20 💎, up to 2) that saves the streak if one day is missed.
- **Practise my tricky ones 🎯:** remembers each question a child got wrong and brings those back, then adds more from the subjects they find hardest. A question leaves the list the moment it is answered right. Always free.
- **Friendlier free plan:** 2 child profiles, 3 practice rounds a day, 7 free subjects, 5 Cedar questions a day. If you ever typed your own `FREE_MAX_CHILDREN`, `FREE_PRACTICE_PER_DAY`, `FREE_SUBJECTS` or `FREE_AI_PER_DAY` in Render, those values win: change or delete them there to use the new defaults.
- **League:** the computer buddies now score a bit lower, so a child who plays most days can reach the top 5. The League page has an **Invite friends** button (behind the grown-up check) that shares the app link by WhatsApp or the phone share sheet. More real children means fewer computer buddies, automatically.

## 10. Email codes (OTP) with Brevo
Brevo now also sends one-time 6-digit codes. Nothing extra to set up beyond steps 2 and 3.
- **Confirm email:** Grown-ups area > "Confirm your email" > Send me a code. The code lasts 10 minutes, allows 5 tries, and one new code can be asked for each minute.
- **Forgot password:** on the Log in tab, tap "Forgot your password?", enter the email, then the code and a new password. This replaces the old "email the school" message.
- Codes only work once `BREVO_API_KEY` and `MAIL_FROM_EMAIL` are set. Without them, the app says email codes are not switched on yet.
- For codes to reach the inbox (not spam) do the domain step in section 2.3. This matters more for codes than for anything else.

## 11. Refer and earn, free trial, family plan
- **Refer and earn:** every parent has a personal invite link and code (Grown-ups and Upgrade pages, and the League "Invite friends" button). When a friend signs up with it and **confirms their email**, the friend gets **7 days Premium + 20 gems**, and the inviter gets **3 days Premium + 20 gems for every child**, up to 10 friends per family. No reward is paid until the email is confirmed, so fake sign-ups earn nothing. Change the amounts with `REFERRAL_FRIEND_DAYS`, `REFERRAL_FRIEND_GEMS`, `REFERRAL_REFERRER_DAYS`, `REFERRAL_REFERRER_GEMS`, `REFERRAL_MAX_REWARDS` in Render.
- **Free trial:** the Upgrade page offers a once-only free Premium trial (`TRIAL_DAYS`, default 7) after the parent confirms their email.
- **Family plan:** Premium allows `PREMIUM_MAX_CHILDREN` children (5); the new **Family** plan allows `FAMILY_MAX_CHILDREN` (10) at a better price per child. The prices are placeholders in `backend/app/plans.py` (Family: ₦3,500 a month, ₦9,000 a term, ₦27,000 a year). Edit the numbers there, in kobo, and push. Paystack and the WhatsApp fallback work for both plans automatically.

## 12. Email all your parents at once
Two ways, both from **Grown-ups > Admin > 📣 Email** (admin accounts only):
1. **Send from the app (simple, good for school news):** choose who to send to, write a subject and message (blank line = new paragraph, `{name}` = first name), optionally add a button link, press **Send a test to me**, check your inbox, then **Send to everyone**. It greets each parent by first name, includes an Unsubscribe link, and skips anyone who unsubscribed. Brevo's free plan allows about 300 emails a day in total, so each batch stops at `BROADCAST_DAILY_CAP` (250). If the list is longer, press **Send next batch** tomorrow: it carries on where it stopped and never emails anyone twice.
2. **Use Brevo's own campaign editor (best for designed newsletters and big lists):** press **Download parents list (CSV)**, then in Brevo go to Contacts > Import > upload the file, and create a Campaign to that list. People who unsubscribed in the app are already left out.
- Use this for school notices and updates families expect. For pure advertising to people who never agreed to hear from you, get their permission first (Nigeria's data protection law, NDPA).
- Best practice: do a **test** first, keep the subject short, and send in the morning.

## 13. Welcome and invite emails (and keeping Brevo happy)
- **Welcome email:** sent once, right after a parent confirms their email with the code (or signs in with Google). It is never sent to an address nobody has checked, because mail to mistyped addresses bounces and damages your Brevo reputation.
- **Invite-and-earn email:** sent once, only to families who confirmed their email, have played at least one quiz, and joined 3+ days ago. It goes out a few days a week in small batches (40 at most) and contains their personal invite link.
- **To stay in good standing with Brevo:** send from an address on your own domain with the domain authenticated (never a Gmail address), never send test emails in a loop, never import bought or old lists, and keep every email's Unsubscribe link.

## 14. Brevo reinstated you "as an exception": the rules to keep
Brevo restored sending on condition that you keep to what you told them: transactional emails and occasional notices to parents who signed up themselves, an unsubscribe link in every email, and your planned volume (about 100 a day, 300 at most). To stay safe the app now:
- sends reminders and weekly reports **only to parents who confirmed their email** with a code (`EMAIL_UNVERIFIED=false`). Parents confirm in Grown-ups > Confirm your email.
- keeps the promotional **invite-a-friend email switched off** (`INVITE_EMAILS=false`). The in-app invite link and rewards still work. Turn the email on only after a few weeks of clean sending.
- To ask existing parents to confirm their email, use Admin > Email > audience "Parents who have not confirmed their email". Send a test to yourself first, and do this once, not repeatedly.
- Never use Brevo for PLS Tech's own marketing from this account, and never send to a bought or old list.

## 15. How the emails look (logo and design)
Every email (codes, reminders, weekly report, welcome, announcements) uses one design: green header with the school logo, big friendly title, a button, and a footer with Unsubscribe. The logo is loaded from your app address (`APP_URL` + `icons/school-logo.png`), so it shows once the new code is pushed and `APP_URL` is set. To use another logo, set `MAIL_LOGO_URL` in Render to any public https image address. Emails also carry Gmail/Outlook's own one-click Unsubscribe button.

## 16. If something goes wrong
| Problem | Fix |
|---|---|
| Workflow says `403` | `CRON_SECRET` in GitHub and Render are not exactly the same |
| `"email_configured": false` | `BREVO_API_KEY` or `MAIL_FROM_EMAIL` missing in Render |
| Brevo says sender not allowed | the sender is not verified yet (step 2) |
| First request is very slow / times out | free Render server was asleep; the workflow retries by itself |
| Emails go to spam | add the domain records in Brevo (step 2.3) |
| Meta says "pixel not detected" | wait 10 minutes after the push, hard refresh, switch off ad blocker, check the site is the new version |
| Invite link opens the wrong address | set `APP_URL` in Render to your app address |
| No code email arrives | check the Brevo sender is verified, look in spam, and try again after a minute |
| Bell shows nothing | the child has already done today's quiz and has no homework due: that is correct |
