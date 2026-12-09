# Google Cloud free VM (24x7, no sleeping)

Google's free tier gives ONE `e2-micro` VM per month in `us-west1`, `us-central1` or `us-east1`, 30 GB standard disk and 1 GB outbound traffic.
The limit is by hours, and one VM running all month fits, so this is the only free place that really runs 24x7 (no 15-minute sleep like Render).
A billing account with a card is required (a $0-$1 hold, not a charge). Staying inside the limits costs nothing; going over (second VM, bigger machine, SSD disk, other region, more than 1 GB traffic) is billed. Set a budget alert.

## One-time setup (gcloud on your PC, `gcloud init` first)
    gcloud compute instances create aio --zone=us-central1-a --machine-type=e2-micro --boot-disk-size=30GB --boot-disk-type=pd-standard ^
      --image-family=debian-12 --image-project=debian-cloud --tags=http-server ^
      --metadata-from-file=startup-script=deploy/gcp/startup.sh ^
      --metadata=repo=Vishal8736/cheaperdeals-api,ADMIN_USERNAME=admin,ADMIN_PASSWORD=CHANGE_ME,DATABASE_URL=postgresql+psycopg://...neon...
    gcloud compute firewall-rules create aio-http --allow=tcp:80 --target-tags=http-server
(Linux/macOS: use `\` instead of `^`.) Open `http://<external-ip>/` after ~5 minutes. Private repo: add `repo-token=<token with repo read>` to --metadata.
New code you push to GitHub is pulled by the VM every 30 minutes. Logs: `gcloud compute ssh aio -- journalctl -u aio -f`.
