import unittest
import os
from unittest.mock import patch
from studio_host import hosted_app

class Host(unittest.TestCase):
    def test_integration(self):
        url='postgresql://db.example.test/frontier?sslmode=require'
        with patch.dict(os.environ, {'VERCEL_ENV':'production','POSTGRES_URL':url,'FRONTIER_ORIGIN':'https://frontier-studio-amber.vercel.app'},clear=True):
            app=hosted_app()
            self.assertEqual(app.config.get('DB'),url)
            self.assertTrue(app.config['SECURE'])
            os.environ['VERCEL_ENV']='preview'
            self.assertEqual(hosted_app().test_client().get('/api/library').status_code,503)
