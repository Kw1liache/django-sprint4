from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.generic import (
    CreateView, DeleteView, DetailView, ListView, UpdateView,
)

from .forms import CommentForm, PostForm, ProfileForm
from .models import Category, Comment, Post, User, get_published_posts


class PostListView(ListView):
    paginate_by = 10

    def get_posts(self):
        return get_published_posts()

    def get_queryset(self):
        return (
            self.get_posts().select_related('author', 'location', 'category')
            .annotate(comment_count=Count('comments'))
            .order_by('-pub_date', '-pk')
        )

    def paginate_queryset(self, queryset, page_size):
        paginator = self.get_paginator(queryset, page_size)
        page = paginator.get_page(self.request.GET.get(self.page_kwarg))
        return paginator, page, page.object_list, page.has_other_pages()


class IndexView(PostListView):
    template_name = 'blog/index.html'


class CategoryPostsView(PostListView):
    template_name = 'blog/category.html'

    def get_posts(self):
        self.category = get_object_or_404(
            Category, slug=self.kwargs['category_slug'], is_published=True,
        )
        return get_published_posts(self.category.posts.all())

    def get_context_data(self, **kwargs):
        return super().get_context_data(category=self.category, **kwargs)


class ProfileView(PostListView):
    template_name = 'blog/profile.html'

    def get_posts(self):
        self.profile = get_object_or_404(
            User, username=self.kwargs['username'],
        )
        posts = self.profile.posts.all()
        if self.request.user == self.profile:
            return posts
        return get_published_posts(posts)

    def get_context_data(self, **kwargs):
        return super().get_context_data(profile=self.profile, **kwargs)


class UpdateFieldsMixin:
    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.save(update_fields=form.fields)
        return HttpResponseRedirect(self.get_success_url())


class ProfileUpdateView(LoginRequiredMixin, UpdateFieldsMixin, UpdateView):
    form_class = ProfileForm
    template_name = 'blog/user.html'
    http_method_names = ['get', 'head', 'post']

    def get_object(self, queryset=None):
        return self.request.user

    def get_success_url(self):
        return reverse(
            'blog:profile', kwargs={'username': self.object.username},
        )


def get_visible_posts(user):
    posts = get_published_posts()
    if user.is_authenticated:
        posts = posts | Post.objects.filter(author=user)
    return posts


def get_visible_post(user, post_id):
    return get_object_or_404(get_visible_posts(user), pk=post_id)


@require_safe
@never_cache
def post_image(request, image_name):
    post = get_visible_posts(request.user).filter(image=image_name).first()
    if post is None:
        raise Http404
    try:
        image = post.image.open('rb')
    except FileNotFoundError as error:
        raise Http404 from error
    return FileResponse(image)


def post_context(post, form):
    return {
        'post': post,
        'form': form,
        'comments': post.comments.select_related('author'),
    }


class PostDetailView(DetailView):
    template_name = 'blog/detail.html'
    pk_url_kwarg = 'id'

    def get_queryset(self):
        return get_visible_posts(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(post_context(self.object, CommentForm()))
        return context


class PostCreateView(LoginRequiredMixin, CreateView):
    form_class = PostForm
    template_name = 'blog/create.html'
    http_method_names = ['get', 'head', 'post']

    def form_valid(self, form):
        form.instance.author = self.request.user
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            'blog:profile',
            kwargs={'username': self.request.user.username},
        )


class AuthorRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    http_method_names = ['get', 'head', 'post']

    def get_object(self, queryset=None):
        # Проверка прав и стандартный CBV используют один объект.
        if not hasattr(self, 'object'):
            self.object = super().get_object(queryset)
        return self.object

    def test_func(self):
        return self.get_object().author_id == self.request.user.pk

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            post = get_visible_post(self.request.user, self.kwargs['post_id'])
            return redirect('blog:post_detail', id=post.pk)
        return super().handle_no_permission()

    def get_success_url(self):
        return reverse(
            'blog:post_detail', kwargs={'id': self.kwargs['post_id']},
        )


class PostAuthorMixin(AuthorRequiredMixin):
    template_name = 'blog/create.html'
    pk_url_kwarg = 'post_id'

    def get_queryset(self):
        return get_visible_posts(self.request.user)


class PostUpdateView(PostAuthorMixin, UpdateFieldsMixin, UpdateView):
    form_class = PostForm


class PostDeleteView(PostAuthorMixin, DeleteView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['form'] = PostForm(instance=self.object)
        return context

    def get_success_url(self):
        return reverse(
            'blog:profile', kwargs={'username': self.request.user.username},
        )


class CommentCreateView(LoginRequiredMixin, CreateView):
    form_class = CommentForm
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        self.parent_post = get_visible_post(request.user, kwargs['post_id'])
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.author = self.request.user
        form.instance.post = self.parent_post
        return super().form_valid(form)

    def form_invalid(self, form):
        return render(
            self.request, 'blog/detail.html',
            post_context(self.parent_post, form),
        )

    def get_success_url(self):
        return reverse(
            'blog:post_detail', kwargs={'id': self.parent_post.pk},
        )


class CommentAuthorMixin(AuthorRequiredMixin):
    template_name = 'blog/comment.html'
    pk_url_kwarg = 'comment_id'
    context_object_name = 'comment'

    def get_queryset(self):
        return Comment.objects.filter(post_id=self.kwargs['post_id'])


class CommentUpdateView(CommentAuthorMixin, UpdateFieldsMixin, UpdateView):
    form_class = CommentForm


class CommentDeleteView(CommentAuthorMixin, DeleteView):
    pass
