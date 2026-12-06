import unittest
from unittest.mock import patch

import app as app_module


class CartillaNavigationTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_dashboard_groups_indicators_and_keeps_charts_on_separate_pages(self):
        with patch('app.get_db_or_fallback', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as session:
                    session['usuario'] = 'Milena'
                    session['rol'] = 'administrador'
                response = client.get('/dashboard')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.count(b'data-cartilla-page'), 4)
        self.assertIn(b'data-cartilla-label="Indicadores principales"', response.data)
        self.assertEqual(response.data.count(b'class="kpi-card'), 4)
        self.assertIn(b'/static/js/cartilla.js', response.data)
        self.assertIn(b'data-menu-toggle aria-controls="menu-radial-overlay" aria-expanded="false"', response.data)
        self.assertIn(b'class="radial-menu-overlay" id="menu-radial-overlay"', response.data)
        self.assertEqual(response.data.count(b'<path class="radial-menu-sector'), 6)
        self.assertIn(b'class="radial-menu-center" data-menu-close', response.data)

    def test_associate_form_keeps_all_fields_in_one_cartilla_page(self):
        with patch('app.get_db_or_fallback', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as session:
                    session['usuario'] = 'Milena'
                    session['rol'] = 'administrador'
                response = client.get('/nuevo-asociado')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-cartilla', response.data)
        self.assertIn(b'name="nombre"', response.data)
        self.assertIn(b'name="frecuencia_pago"', response.data)
        self.assertIn(b'name="viviendas[]"', response.data)
        self.assertNotIn(b'data-cartilla-page', response.data)

    def test_pqr_form_keeps_all_fields_in_one_cartilla_page(self):
        with app_module.app.test_client() as client:
            with client.session_transaction() as session:
                session['usuario'] = 'Ana Torres'
                session['rol'] = 'usuario'
                session['documento'] = '123456789'
            response = client.get('/radicar-pqr')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-cartilla', response.data)
        self.assertIn(b'name="tipo"', response.data)
        self.assertIn(b'name="asunto"', response.data)
        self.assertNotIn(b'data-cartilla-page', response.data)

    def test_pqrs_groups_all_charts_on_one_cartilla_page(self):
        with patch('app.get_db_or_fallback', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as session:
                    session['usuario'] = 'Milena'
                    session['rol'] = 'administrador'
                response = client.get('/pqrs')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'class="pqrs-chart-grid mb-4" data-cartilla-page', response.data)
        self.assertIn('data-cartilla-label="Gráficos de PQRS"'.encode('utf-8'), response.data)
        self.assertEqual(response.data.count(b'graficaPQRS'), 8)


if __name__ == '__main__':
    unittest.main()
