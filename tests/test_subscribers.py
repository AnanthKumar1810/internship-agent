import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.discovery import Posting
from agent.subscriber_matching import Preferences,match
from agent.subscribers import Subscribers,send_daily,unsubscribe_proof

class SubscriberTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Subscribers(Path(self.temp.name)/"subscribers.db")
        self.env=patch.dict(os.environ,{"SUBSCRIBER_PUBLIC_URL":"https://internships.example.com","SUBSCRIBER_SECRET":"x"*48,"SMTP_USER":"sender@example.com"})
        self.env.start()
        self.addCleanup(self.env.stop)
    def posting(self,description="Students from any year. Training provided.",location="Remote"):
        return Posting("source:1","https://example.com/jobs/1","Machine Learning Intern","Example",location,description,status="open")
    def test_year_and_remote(self):
        prefs=Preferences(2,("ai-ml",),True,False,True)
        self.assertIsNone(match(self.posting("Only final-year students"),prefs))
        self.assertIsNone(match(self.posting("Eligibility unspecified"),prefs))
        self.assertIsNone(match(self.posting(location="Office"),prefs))
        self.assertEqual(match(self.posting(),prefs)["eligibility"],"year stated")
    def test_opt_in_and_dedup(self):
        prefs=Preferences(2,("ai-ml",))
        token=self.store.request("student@example.com",prefs)
        sent=[]
        send_daily(self.store,[self.posting()],sent.append,"2026-12-05")
        self.assertEqual(sent,[])
        self.assertTrue(self.store.confirm(token))
        self.assertFalse(self.store.confirm(token))
        send_daily(self.store,[self.posting()],sent.append,"2026-12-05")
        send_daily(self.store,[self.posting()],sent.append,"2026-12-05")
        self.assertEqual(len(sent),1)
        self.assertIn("1 new matches",sent[0]["Subject"])
        send_daily(self.store,[self.posting()],sent.append,"2026-12-06")
        self.assertIn("0 new matches",sent[1]["Subject"])
        proof=unsubscribe_proof("student@example.com","x"*48)
        self.assertTrue(self.store.stop("student@example.com",proof,"x"*48))
        send_daily(self.store,[self.posting()],sent.append,"2026-12-07")
        self.assertEqual(len(sent),2)
    def test_isolation(self):
        for email,domain in [("a@example.com","ai-ml"),("b@example.com","software")]:
            self.assertTrue(self.store.confirm(self.store.request(email,Preferences(2,(domain,)))))
        sent=[]
        send_daily(self.store,[self.posting()],sent.append,"2026-12-05")
        self.assertEqual(len(sent),2)
        self.assertIn("1 new matches",sent[0]["Subject"])
        self.assertIn("0 new matches",sent[1]["Subject"])

if __name__=="__main__":
    unittest.main()
