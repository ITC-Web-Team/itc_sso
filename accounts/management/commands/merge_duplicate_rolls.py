from collections import defaultdict

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import LoginSession, Profile, Project, SSOSession


class Command(BaseCommand):
    help = (
        'Merge accounts whose roll numbers differ only by case (e.g. 21B050001 / 21b050001) '
        'and lowercase every roll number. Dry run unless --apply is given.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write changes (default: dry run)')

    def handle(self, *args, **options):
        apply = options['apply']
        groups = defaultdict(list)
        for user in User.objects.select_related('profile').order_by('date_joined', 'id'):
            groups[user.username.lower()].append(user)

        merged = renamed = 0
        with transaction.atomic():
            for key, users in groups.items():
                keeper = self.pick_keeper(users)
                dups = [u for u in users if u.pk != keeper.pk]
                # Same IITB email, so a verification on any duplicate carries over
                inherit_verified = any(
                    getattr(d, 'profile', None) and d.profile.email_verified for d in dups
                )
                if apply and inherit_verified and getattr(keeper, 'profile', None):
                    Profile.objects.filter(user=keeper).update(email_verified=True)
                for dup in dups:
                    self.stdout.write(f'merge {dup.username!r} (id={dup.pk}) -> {keeper.username!r} (id={keeper.pk})')
                    merged += 1
                    if apply:
                        LoginSession.objects.filter(user=dup).update(user=keeper)
                        SSOSession.objects.filter(user=dup).update(user=keeper)
                        Project.objects.filter(owner=dup).update(owner=keeper)
                        dup.delete()  # cascades to its Profile
                if keeper.username != key or getattr(keeper, 'profile', None) and keeper.profile.roll != key:
                    self.stdout.write(f'lowercase {keeper.username!r} -> {key!r}')
                    renamed += 1
                    if apply:
                        keeper.username = key
                        keeper.save(update_fields=['username'])
                        Profile.objects.filter(user=keeper).update(roll=key)
            if not apply:
                transaction.set_rollback(True)

        # Active-login counters may have shifted after reassigning sessions
        if apply:
            for project in Project.objects.all():
                project.active_logins = LoginSession.objects.filter(project=project, active=True).count()
                project.save(update_fields=['active_logins'])

        mode = 'Applied' if apply else 'Dry run (use --apply to write)'
        self.stdout.write(self.style.SUCCESS(f'{mode}: {merged} merged, {renamed} lowercased'))

    @staticmethod
    def pick_keeper(users):
        """
        Prefer the account whose username is already lowercase (its password wins),
        then a verified account, then the most recent login, then the oldest.
        """
        def score(u):
            profile = getattr(u, 'profile', None)
            return (
                u.username == u.username.lower(),
                bool(profile and profile.email_verified),
                u.last_login.timestamp() if u.last_login else 0,
            )
        return max(users, key=score)
