import unittest
from unittest.mock import patch

import app as app_module


class PublicationBookTests(unittest.TestCase):
    def test_homepage_renders_one_page_per_publication_with_controls(self):
        publications = [
            {'id': 1, 'titulo': 'Aviso uno', 'contenido': 'Contenido uno', 'activo': 1, 'actualizado_en': ''},
            {'id': 2, 'titulo': 'Aviso dos', 'contenido': 'Contenido dos', 'activo': 1, 'actualizado_en': ''},
        ]
        with patch('app.get_db', return_value=None), patch('app.DEMO_PUBLICACIONES', publications):
            response = app_module.app.test_client().get('/')

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Aviso uno', html)
        self.assertIn('<article data-book-page hidden>', html)
        self.assertIn('class="book-tab book-tab-next" data-book-next', html)
        self.assertIn('Página 1 de 2', html)

    def test_empty_publication_book_shows_placeholder_without_page_controls(self):
        with patch('app.get_db', return_value=None), patch('app.DEMO_PUBLICACIONES', []):
            response = app_module.app.test_client().get('/')

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Este libro espera sus primeros avisos', html)
        self.assertIn('Sin publicaciones', html)
        self.assertIn('Página 1 de 1', html)
        self.assertNotIn('class="book-tab book-tab-next"', html)

    def test_public_homepage_shows_only_the_selected_organization(self):
        organizations = [
            {'id': 1, 'nombre': 'Organización principal', 'activo': 1},
            {'id': 2, 'nombre': 'Acueducto La Loma', 'activo': 1},
        ]
        publications = [
            {
                'id': 1,
                'titulo': 'Aviso principal',
                'contenido': 'Principal',
                'activo': 1,
                'organizacion_id': 1,
            },
            {
                'id': 2,
                'titulo': 'Aviso La Loma',
                'contenido': 'La Loma',
                'activo': 1,
                'organizacion_id': 2,
            },
        ]
        with patch('app.get_db', return_value=None), \
                patch('app.DEMO_ORGANIZACIONES', organizations), \
                patch('app.DEMO_PUBLICACIONES', publications):
            response = app_module.app.test_client().get('/?organizacion_id=2')

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Aviso La Loma', html)
        self.assertNotIn('Aviso principal', html)

    def test_admin_home_actions_are_collapsible_and_keep_logout_separate(self):
        with patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                response = client.get('/')

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<details class="home-actions-menu">', html)
        self.assertIn('<summary class="home-actions-toggle">', html)
        self.assertIn('aria-label="Acciones de administración"', html)
        self.assertIn('>Gestionar publicaciones</span>', html)
        self.assertIn('href="/logout"', html)
        self.assertNotIn('Gestionar administradores', html)


if __name__ == '__main__':
    unittest.main()
