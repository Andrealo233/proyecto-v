import unittest
from unittest.mock import Mock, patch

import app as app_module
from werkzeug.security import generate_password_hash


class UserApprovalTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_registration_logs_user_in_without_admin_approval(self):
        with patch('app.get_db', return_value=None), \
                patch.dict(app_module.DEMO_CUENTAS, {}, clear=True):
            with app_module.app.test_client() as client:
                response = client.post('/registro', data={
                    'nombre': 'Ana Torres',
                    'documento': '123456789',
                    'telefono': '3001234567',
                    'clave': 'clave-segura-123',
                    'confirmar_clave': 'clave-segura-123',
                })
                portal = client.get('/portal-usuario')
                with client.session_transaction() as user_session:
                    self.assertEqual(user_session['rol'], 'usuario')
                    self.assertEqual(user_session['documento'], '123456789')

            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers['Location'], '/portal-usuario')
            self.assertEqual(portal.status_code, 200)

    def test_database_registration_does_not_require_approval_column(self):
        cursor = Mock()
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        connection.is_connected.return_value = True

        with patch('app.get_db', return_value=connection):
            with app_module.app.test_client() as client:
                response = client.post('/registro', data={
                    'nombre': 'Ana Torres',
                    'documento': '123456789',
                    'telefono': '3001234567',
                    'clave': 'clave-segura-123',
                    'confirmar_clave': 'clave-segura-123',
                })

        insert_sql = cursor.execute.call_args_list[1][0][0]
        self.assertIn('INSERT INTO usuarios', insert_sql)
        self.assertNotIn('estado_aprobacion', insert_sql)
        self.assertEqual(response.headers['Location'], '/portal-usuario')

    def test_registered_user_can_log_in_without_admin_approval(self):
        account = {
            'nombre': 'Ana Torres',
            'documento': '123456789',
            'telefono': '',
            'clave': generate_password_hash('clave-segura-123'),
        }
        with patch('app.get_db', return_value=None), \
                patch.dict(app_module.DEMO_CUENTAS, {'123456789': account}, clear=True):
            with app_module.app.test_client() as client:
                logged_in = client.post('/login', data={
                    'usuario': '123456789',
                    'clave': 'clave-segura-123',
                    'rol': 'usuario',
                })

            self.assertEqual(logged_in.status_code, 302)
            self.assertEqual(logged_in.headers['Location'], '/portal-usuario')

    def test_user_invoice_history_only_contains_matching_document(self):
        invoices = [
            {'numero': 'F-1', 'documento': '111', 'valor': 15000, 'estado': 'Pendiente'},
            {'numero': 'F-2', 'documento': '222', 'valor': 22000, 'estado': 'Pagada'},
        ]
        with patch('app.get_db_or_fallback', return_value=None), \
                patch('app.DEMO_FACTURAS', invoices):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana Torres'
                    user_session['documento'] = '111'
                    user_session['rol'] = 'usuario'
                response = client.get('/mis-facturas')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'F-1', response.data)
        self.assertNotIn(b'F-2', response.data)

    def test_approved_user_can_view_water_and_graph_but_not_admin_billing(self):
        with patch('app.get_db_or_fallback', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana Torres'
                    user_session['documento'] = '111'
                    user_session['rol'] = 'usuario'
                water = client.get('/agua')
                indicators = client.get('/indicadores-usuario')
                admin_billing = client.get('/facturacion')

        self.assertEqual(water.status_code, 200)
        self.assertEqual(indicators.status_code, 200)
        self.assertIn(b'graficaNivelesTanques', indicators.data)
        self.assertEqual(admin_billing.status_code, 302)

    def test_user_can_only_view_their_own_pqrs(self):
        requests = [
            {
                'codigo': 'P-OWN',
                'tipo': 'Queja',
                'asunto': 'Mi solicitud',
                'sector': 'El Roble',
                'prioridad': 'Media',
                'fecha': '2026-11-30',
                'estado': 'Pendiente',
                'usuario_documento': '111',
            },
            {
                'codigo': 'P-OTHER',
                'tipo': 'Reclamo',
                'asunto': 'Solicitud ajena',
                'sector': 'La Loma',
                'prioridad': 'Alta',
                'fecha': '2026-11-29',
                'estado': 'En proceso',
                'usuario_documento': '222',
            },
        ]
        with patch('app.get_db_or_fallback', return_value=None), \
                patch('app.DEMO_PQRS', requests):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana Torres'
                    user_session['documento'] = '111'
                    user_session['rol'] = 'usuario'
                client.post('/radicar-pqr', data={
                    'tipo': 'Petición',
                    'asunto': 'Nueva solicitud propia',
                    'sector': 'El Roble',
                    'prioridad': 'Media',
                })
                response = client.get('/mis-pqrs')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'P-OWN', response.data)
        self.assertNotIn(b'P-OTHER', response.data)
        self.assertIn(b'Nueva solicitud propia', response.data)


if __name__ == '__main__':
    unittest.main()
