import os
import unittest
from unittest.mock import Mock, patch

import app as app_module
from werkzeug.security import check_password_hash


class RoleUseCaseTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_superadmin_login_uses_server_configured_identity(self):
        with patch.dict(os.environ, {
            'SUPERADMIN_USERNAME': 'root-owner',
            'SUPERADMIN_PASSWORD': 'strong-password',
        }), patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                response = client.post('/login', data={
                    'usuario': 'root-owner',
                    'clave': 'strong-password',
                    'rol': 'superadministrador',
                })
                with client.session_transaction() as user_session:
                    self.assertEqual(user_session['rol'], 'superadministrador')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/dashboard')

    def test_admin_cannot_open_superadmin_management(self):
        with patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.get('/administradores')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/')

    def test_superadmin_can_open_account_management_page(self):
        with patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Root'
                    user_session['rol'] = 'superadministrador'
                response = client.get('/administradores')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'migracion_roles_servicios_auditoria.sql', response.data)

    def test_database_admin_login_sets_admin_role(self):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'usuario': 'operador',
            'nombre': 'Operador',
            'clave': app_module.generate_password_hash('clave-segura-123'),
            'activo': 1,
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        connection.is_connected.return_value = True

        with patch('app.get_db', return_value=connection):
            with app_module.app.test_client() as client:
                response = client.post('/login', data={
                    'usuario': 'operador',
                    'clave': 'clave-segura-123',
                    'rol': 'administrador',
                })
                with client.session_transaction() as user_session:
                    self.assertEqual(user_session['rol'], 'administrador')
                    self.assertEqual(user_session['usuario'], 'operador')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/dashboard')
        self.assertIn('FROM administradores', cursor.execute.call_args[0][0])

    def test_admin_can_create_an_organization_in_demo_mode(self):
        organizations = [{
            'id': 1,
            'nombre': 'Organización principal',
            'municipio': '',
            'vereda': '',
            'activo': 1,
        }]
        with patch('app.DEMO_ORGANIZACIONES', organizations), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.post('/organizaciones', data={
                    'nombre': 'Acueducto La Loma',
                    'municipio': 'Medellín',
                    'vereda': 'La Loma',
                })
                page = client.get('/organizaciones')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(organizations[1]['id'], 2)
        self.assertIn(b'Acueducto La Loma', page.data)

    def test_superadmin_creates_a_hashed_administrator_account(self):
        cursor = Mock()
        connection = Mock()
        connection.cursor.return_value = cursor
        connection.is_connected.return_value = True
        with patch.dict(os.environ, {'SUPERADMIN_USERNAME': 'root-owner'}), \
                patch('app.get_db', return_value=connection):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'root-owner'
                    user_session['rol'] = 'superadministrador'
                response = client.post('/administradores', data={
                    'nombre': 'Operador',
                    'usuario': 'operador',
                    'clave': 'clave-segura-123',
                })

        self.assertEqual(response.status_code, 302)
        inserted = cursor.execute.call_args[0][1]
        self.assertEqual(inserted[0:2], ('operador', 'Operador'))
        self.assertTrue(check_password_hash(inserted[2], 'clave-segura-123'))

    def test_superadmin_request_is_persisted_in_audit_log(self):
        cursor = Mock()
        connection = Mock()
        connection.cursor.return_value = cursor
        connection.is_connected.return_value = True

        with patch.dict(app_module.app.config, {'TEST_AUDIT_ENABLED': True}), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=connection):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Root'
                    user_session['rol'] = 'superadministrador'
                response = client.get('/dashboard')

        self.assertEqual(response.status_code, 200)
        audit_sql = cursor.execute.call_args[0][0]
        self.assertIn('INSERT INTO auditoria', audit_sql)
        self.assertIn('dashboard', cursor.execute.call_args[0][1])


class CommunityServiceUseCaseTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_user_can_request_only_a_published_service_and_track_it(self):
        services = [
            {'id': 1, 'titulo': 'Salón comunitario', 'descripcion': 'Uso por reserva.', 'activo': 1},
            {'id': 2, 'titulo': 'Servicio interno', 'descripcion': 'No publicado.', 'activo': 0},
        ]
        requests = [{
            'id': 9,
            'servicio_id': 2,
            'servicio_titulo': 'Solicitud ajena',
            'usuario_documento': '222',
            'detalle': 'Privada',
            'estado': 'Pendiente',
            'creado_en': '2026-12-01',
        }]
        with patch('app.DEMO_SERVICIOS_COMUNITARIOS', services), \
                patch('app.DEMO_SOLICITUDES_SERVICIOS', requests), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana'
                    user_session['documento'] = '111'
                    user_session['rol'] = 'usuario'
                response = client.post('/servicios-comunitarios/solicitar', data={
                    'servicio_id': '1',
                    'detalle': 'Reunión de la vereda',
                })
                page = client.get('/servicios-comunitarios')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]['usuario_documento'], '111')
        self.assertEqual(requests[1]['estado'], 'Pendiente')
        self.assertIn(b'Sal\xc3\xb3n comunitario', page.data)
        self.assertNotIn(b'Servicio interno', page.data)
        self.assertNotIn(b'Solicitud ajena', page.data)
        self.assertIn(b'Reuni\xc3\xb3n de la vereda', page.data)

    def test_user_only_sees_services_from_their_organization(self):
        services = [
            {'id': 1, 'titulo': 'Servicio propio', 'descripcion': 'Visible.', 'activo': 1, 'organizacion_id': 1},
            {'id': 2, 'titulo': 'Servicio de otra organización', 'descripcion': 'Privado.', 'activo': 1, 'organizacion_id': 2},
        ]
        with patch('app.DEMO_SERVICIOS_COMUNITARIOS', services), \
                patch('app.DEMO_SOLICITUDES_SERVICIOS', []), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana'
                    user_session['documento'] = '111'
                    user_session['organizacion_id'] = 1
                    user_session['rol'] = 'usuario'
                response = client.get('/servicios-comunitarios')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Servicio propio', response.data)
        self.assertNotIn(b'Servicio de otra organizaci\xc3\xb3n', response.data)

    def test_admin_can_publish_a_community_service(self):
        services = []
        with patch('app.DEMO_SERVICIOS_COMUNITARIOS', services), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.post('/servicios-comunitarios/publicar', data={
                    'titulo': 'Jornada comunitaria',
                    'descripcion': 'Inscripción para apoyar la actividad.',
                    'activo': '1',
                })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(services[0]['titulo'], 'Jornada comunitaria')
        self.assertEqual(services[0]['activo'], 1)

    def test_admin_can_change_community_request_status(self):
        requests = [{
            'id': 1,
            'servicio_id': 3,
            'servicio_titulo': 'Salón comunitario',
            'usuario_documento': '111',
            'detalle': '',
            'estado': 'Pendiente',
            'creado_en': '2026-12-01',
        }]
        with patch('app.DEMO_SOLICITUDES_SERVICIOS', requests), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.post('/solicitudes-servicios/1/estado', data={
                    'estado': 'Aprobada',
                })
                page = client.get('/servicios-comunitarios')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(requests[0]['estado'], 'Aprobada')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Seguimiento de solicitudes', page.data)

    def test_admin_can_suspend_an_associate_service(self):
        associates = [{
            'id': 42,
            'nombre': 'Ana Torres',
            'documento': '111',
            'telefono': '',
            'vereda': 'El Roble',
            'viviendas': [],
            'frecuencia_pago': 'Mensual',
            'estado': 'Activo',
        }]
        with patch('app.DEMO_USUARIOS', associates), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.post('/asociados/42/estado', data={
                    'estado': 'Suspendido',
                })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(associates[0]['estado'], 'Suspendido')


class PqrsTrackingUseCaseTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_admin_can_close_a_pqrs_and_update_its_followup_state(self):
        requests = [{
            'codigo': 'P-TEST',
            'tipo': 'Petición',
            'asunto': 'Seguimiento de prueba',
            'sector': 'El Roble',
            'prioridad': 'Media',
            'fecha': '2026-12-01',
            'estado': 'Pendiente',
        }]
        with patch('app.DEMO_PQRS', requests), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.post('/pqrs/P-TEST/estado', data={'estado': 'Resuelto'})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(requests[0]['estado'], 'Resuelto')


if __name__ == '__main__':
    unittest.main()
